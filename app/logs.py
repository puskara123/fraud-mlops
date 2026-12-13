"""Structured log events (contracts/log_event.schema.json).

Each event is one JSON line, written to stdout and queued for Logstash. A daemon thread keeps one TCP
connection to Logstash and drains the queue; scoring never waits for it. If Logstash is down,
lines wait in a bounded deque (the oldest drop first) while the sender retries with backoff.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
QUEUE_MAX = 10_000
BACKOFF_START, BACKOFF_MAX = 1.0, 30.0


class EventLog:
    def __init__(self) -> None:
        self.service = "fraud-api"
        self.pod = socket.gethostname()
        self.build_tag = "dev"
        self.min_level = LEVELS["INFO"]
        self.queue: deque[str] = deque(maxlen=QUEUE_MAX)
        self.listeners: list[Callable[[dict], None]] = []
        self._wake = threading.Event()
        self._sender: threading.Thread | None = None
        self._stop = threading.Event()
        self._target: tuple[str, int] | None = None

    def configure(
        self, *, pod: str, build_tag: str, level: str, logstash_host: str, logstash_port: int
    ) -> None:
        self.pod, self.build_tag = pod, build_tag
        self.min_level = LEVELS.get(level, LEVELS["INFO"])
        self._target = (logstash_host, logstash_port) if logstash_host else None
        if self._target and self._sender is None:
            self._stop.clear()
            self._sender = threading.Thread(target=self._run_sender, name="logstash-sender", daemon=True)
            self._sender.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._sender is not None:
            self._sender.join(timeout=2)
        self._sender = None

    def emit(self, event_type: str, level: str = "INFO", **fields) -> dict | None:
        if LEVELS[level] < self.min_level:
            return None
        event = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "event_type": event_type,
            "service": self.service,
            "level": level,
            "pod": self.pod,
            "build_tag": self.build_tag,
            **fields,
        }
        line = json.dumps(event, separators=(",", ":"))
        print(line, file=sys.stdout, flush=True)
        if self._target:
            self.queue.append(line)
            self._wake.set()
        for listener in list(self.listeners):
            listener(event)
        return event

    # ---- Logstash sender (daemon thread) ----

    def _connect(self) -> socket.socket:
        return socket.create_connection(self._target, timeout=3)

    def _run_sender(self) -> None:
        conn: socket.socket | None = None
        backoff = BACKOFF_START
        while not self._stop.is_set():
            if not self.queue:
                self._wake.wait(timeout=1)
                self._wake.clear()
                continue
            if conn is None:
                try:
                    conn = self._connect()
                    backoff = BACKOFF_START
                except OSError:
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX)
                    continue
            try:
                line = self.queue.popleft()
            except IndexError:
                continue
            try:
                conn.sendall(line.encode() + b"\n")
            except OSError:
                self.queue.appendleft(line)
                conn.close()
                conn = None
        if conn is not None:
            conn.close()


log = EventLog()
emit = log.emit


def wait_for_queue_drain(timeout: float = 5.0) -> bool:
    """Test helper: wait until the Logstash queue is empty."""
    deadline = time.monotonic() + timeout
    while log.queue and time.monotonic() < deadline:
        time.sleep(0.02)
    return not log.queue
