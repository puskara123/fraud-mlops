"""The decisioning API against contracts/api.schema.json and contracts/README.md."""

import json
import socket
import threading
import time

import pytest

from tests.api.helpers import (
    API_KEY,
    CHAMPION,
    HEADERS,
    LOG_VALIDATOR,
    POLICY_VERSION,
    assert_valid,
    fixture_rows,
    request_body,
    wait_until,
    write_policy,
)

ROWS = fixture_rows()


def score(client, row, headers=HEADERS):
    return client.post("/v1/score", json=request_body(row), headers=headers)


def approved_row(client):
    """A legitimate row the model alone approves (no rule hit)."""
    for row in ROWS:
        if row["is_fraud"] == 0 and row["type"] == "TRANSFER":
            body = score(client, row).json()
            if body["decision"] == "approve" and body["rule_hit"] is None:
                return row, body
    pytest.fail("no approved TRANSFER in the fixture")


# ---- health, readiness, home ----


def test_health_ready_home(make_client):
    with make_client() as c:
        r = c.get("/health")
        assert r.status_code == 200
        assert_valid("HealthResponse", r.json())
        r = c.get("/ready")
        assert r.status_code == 200
        body = r.json()
        assert_valid("ReadyResponse", body)
        assert body["status"] == "ready" and body["build_tag"] == "test-build-1"
        assert body["model_version"] == CHAMPION and body["policy_version"] == POLICY_VERSION
        home = c.get("/").text
        assert "test-build-1" in home and "Fraud Decisioning Platform" in home and CHAMPION in home


def test_not_ready_when_bundle_missing(make_client, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "current.txt").write_text("v9\n")
    with make_client(MODELS_DIR=str(models)) as c:
        r = c.get("/ready")
        assert r.status_code == 503
        assert_valid("ReadyResponse", r.json())
        assert r.json()["status"] == "not_ready" and "v9" in r.json()["reason"]
        assert score(c, ROWS[0]).status_code == 503
        assert c.get("/health").status_code == 200  # liveness still passes


def test_not_ready_without_api_key(make_client):
    with make_client(API_KEY=None) as c:
        r = c.get("/ready")
        assert r.status_code == 503 and r.json()["reason"] == "API_KEY is not set"
        assert score(c, ROWS[0], headers={"X-API-Key": ""}).status_code == 401


def test_bad_policy_at_startup_then_fixed_without_restart(make_client, policy_path, events):
    write_policy(policy_path, review=0.9, decline=0.1)
    with make_client() as c:
        assert c.get("/ready").status_code == 503
        failed = [e for e in events if e["event_type"] == "policy_reload_failed"]
        assert failed and failed[0]["policy_version"] == POLICY_VERSION
        write_policy(policy_path)
        assert wait_until(lambda: c.get("/ready").status_code == 200)


# ---- auth and validation ----


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_auth(make_client, headers):
    with make_client() as c:
        for r in (
            score(c, ROWS[0], headers),
            c.get("/v1/policy", headers=headers),
            c.post("/v1/feedback", json={"txn_id": "t-1", "is_fraud": True}, headers=headers),
        ):
            assert r.status_code == 401
            assert r.json() == {"detail": "invalid or missing API key"}


@pytest.mark.parametrize(
    "change",
    [
        {"amount": -1.0},
        {"type": "BITCOIN"},
        {"extra": 1},
        {"step": "5"},
        {"step": 0},
        {"txn_id": "bad id!"},
        {"name_dest": ""},
    ],
    ids=[
        "negative-amount",
        "unknown-type",
        "extra-field",
        "string-step",
        "zero-step",
        "bad-txn-id",
        "empty-payee",
    ],
)
def test_invalid_bodies_are_422(make_client, change):
    with make_client() as c:
        body = {**request_body(ROWS[0]), **change}
        assert c.post("/v1/score", json=body, headers=HEADERS).status_code == 422


# ---- decisions ----


def test_responses_match_schema(make_client):
    with make_client() as c:
        for row in ROWS[:40] + [r for r in ROWS if r["is_fraud"]][:10]:
            r = score(c, row)
            assert r.status_code == 200
            assert_valid("ScoreResponse", r.json())
            assert r.json()["txn_id"] == row["txn_id"]


def test_blocklist_declines_even_when_model_approves(make_client, policy_path):
    with make_client() as c:
        row, before = approved_row(c)
    write_policy(policy_path, version="p98", blocklist=[{"payee": row["name_dest"], "reason": "test"}])
    with make_client() as c:
        body = score(c, row).json()
    assert before["decision"] == "approve"
    assert body["decision"] == "decline" and body["rule_hit"] == "BLOCKLIST"
    assert body["fraud_probability"] == before["fraud_probability"]  # the model still scores


def test_hard_limit_gives_at_least_review(make_client):
    with make_client() as c:
        row, _ = approved_row(c)
        body = score(c, {**row, "amount": 2_000_000.0, "old_balance_orig": 5_000_000.0}).json()
    assert body["rule_hit"] == "HARD_LIMIT_TRANSFER"
    assert body["decision"] in ("review", "decline")


def test_draining_transfer_frauds_are_declined_with_drain_reason(make_client):
    drains = [
        r for r in ROWS if r["is_fraud"] and r["type"] == "TRANSFER" and r["amount"] == r["old_balance_orig"]
    ]
    assert drains, "fixture has no exact-drain TRANSFER fraud"
    with make_client() as c:
        bodies = [score(c, r).json() for r in drains]
    assert all(b["decision"] == "decline" for b in bodies)
    with_drain = sum("DRAINS_ORIGIN" in [x["code"] for x in b["reasons"]] for b in bodies)
    assert with_drain / len(bodies) >= 0.75
    for b in bodies:
        contributions = [x["contribution"] for x in b["reasons"]]
        assert contributions == sorted(contributions, reverse=True) and all(v > 0 for v in contributions)


# ---- policy endpoint and hot reload ----


def test_policy_view(make_client):
    with make_client() as c:
        body = c.get("/v1/policy", headers=HEADERS).json()
    assert_valid("PolicyView", body)
    assert body["policy_version"] == POLICY_VERSION and body["blocklist_size"] == 0


def test_hot_reload_and_rejected_policy(make_client, policy_path, events):
    with make_client() as c:
        row = next(
            r for r in ROWS if r["is_fraud"] == 0 and 0.01 < score(c, r).json()["fraud_probability"] < 0.4
        )
        before = score(c, row).json()
        assert before["decision"] == "approve"
        low = round(before["fraud_probability"] / 2, 4)

        write_policy(policy_path, version="p99", review=low, decline=low)
        start = time.monotonic()
        assert wait_until(lambda: c.get("/v1/policy", headers=HEADERS).json()["policy_version"] == "p99")
        assert time.monotonic() - start < 10
        after = score(c, row).json()
        assert after["decision"] == "decline" and after["policy_version"] == "p99"
        assert any(
            e["event_type"] == "policy_reload" and e["previous_version"] == POLICY_VERSION for e in events
        )

        write_policy(policy_path, version="p100", review=0.9, decline=0.1)
        assert wait_until(lambda: any(e["event_type"] == "policy_reload_failed" for e in events))
        assert c.get("/v1/policy", headers=HEADERS).json()["policy_version"] == "p99"
        failed = next(e for e in events if e["event_type"] == "policy_reload_failed")
        assert failed["policy_version"] == "p99" and "review" in failed["error"]


def test_model_version_mismatch_warns_once(make_client, policy_path, events):
    write_policy(policy_path, model_version="v9")
    with make_client() as c:
        score(c, ROWS[0])
        warnings = [e for e in events if e["event_type"] == "error" and e["level"] == "WARNING"]
        assert len(warnings) == 1 and "v9" in warnings[0]["message"]
        assert c.get("/ready").status_code == 200  # keeps serving


# ---- feedback ----


def test_feedback(make_client, events):
    with make_client() as c:
        r = c.post("/v1/feedback", json={"txn_id": "t-42", "is_fraud": True}, headers=HEADERS)
        assert r.status_code == 202
        assert_valid("FeedbackResponse", r.json())
        bad = c.post("/v1/feedback", json={"txn_id": "t-42", "is_fraud": "yes"}, headers=HEADERS)
        assert bad.status_code == 422
    label = [e for e in events if e["event_type"] == "label"]
    assert label == [{**label[0], "txn_id": "t-42", "is_fraud": True}]


# ---- logs ----


def test_log_events_are_schema_valid_and_private(make_client, events):
    sample = ROWS[:45] + [r for r in ROWS if r["is_fraud"]][:5]
    with make_client() as c:
        for row in sample:
            assert score(c, row).status_code == 200
        c.post("/v1/feedback", json={"txn_id": sample[0]["txn_id"], "is_fraud": False}, headers=HEADERS)
    scores = [e for e in events if e["event_type"] == "score"]
    assert len(scores) == 50
    assert {e["event_type"] for e in events} >= {"score", "label", "policy_reload", "model_loaded"}
    secrets = {r["name_orig"] for r in sample} | {r["name_dest"] for r in sample} | {API_KEY}
    for e in events:
        errors = [x.message for x in LOG_VALIDATOR.iter_errors(e)]
        assert not errors, (errors, e)
        text = json.dumps(e)
        assert not any(s in text for s in secrets), e
    s = scores[0]
    assert s["pod"] == "pytest-pod" and s["build_tag"] == "test-build-1" and s["ts"].endswith("Z")
    assert len(s["features"]) == 14 and all(isinstance(v, float) for v in s["features"].values())


def _listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    lines: list[str] = []

    def accept():
        conn, _ = srv.accept()
        buf = b""
        conn.settimeout(5)
        try:
            while chunk := conn.recv(65536):
                buf += chunk
                *done, buf = buf.split(b"\n")
                lines.extend(x.decode() for x in done)
        except OSError:
            pass

    threading.Thread(target=accept, daemon=True).start()
    return srv, lines


def test_events_reach_logstash_as_json_lines(make_client):
    srv, lines = _listener()
    port = srv.getsockname()[1]
    with make_client(LOGSTASH_HOST="127.0.0.1", LOGSTASH_PORT=str(port)) as c:
        for row in ROWS[:5]:
            score(c, row)
        assert wait_until(lambda: sum('"event_type":"score"' in x for x in lines) == 5, timeout=5)
    srv.close()
    for line in lines:
        assert LOG_VALIDATOR.is_valid(json.loads(line)), line


def test_scoring_does_not_wait_for_logstash(make_client):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here
    with make_client(LOGSTASH_HOST="127.0.0.1", LOGSTASH_PORT=str(port)) as c:
        start = time.monotonic()
        for row in ROWS[:20]:
            assert score(c, row).status_code == 200
        assert time.monotonic() - start < 3
