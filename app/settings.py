"""Runtime settings from the environment (contracts/image.md). Read once, at startup."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    api_key: str
    build_tag: str
    policy_path: Path
    models_dir: Path
    logstash_host: str
    logstash_port: int
    pod: str
    log_level: str
    policy_poll_seconds: float

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        return cls(
            api_key=env.get("API_KEY", ""),
            build_tag=env.get("BUILD_TAG", "dev"),
            policy_path=Path(env.get("POLICY_PATH", "/etc/fraud/policy.yaml")),
            models_dir=Path(env.get("MODELS_DIR", "/app/ml/models")),
            logstash_host=env.get("LOGSTASH_HOST", "host.docker.internal"),
            logstash_port=int(env.get("LOGSTASH_PORT", "5000")),
            pod=env.get("POD_NAME") or socket.gethostname(),
            log_level=env.get("LOG_LEVEL", "INFO").upper(),
            policy_poll_seconds=float(env.get("POLICY_POLL_SECONDS", "5")),
        )
