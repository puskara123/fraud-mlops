"""fraud-api: the decisioning service (contracts/api.schema.json, contracts/image.md)."""

import hmac
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from app import logs
from app.decision import FeedbackRequest, ScoreRequest, score_request
from app.model_store import BundleError, LoadedModel, load_bundle, load_champion, read_pointer
from app.policy import ActivePolicy, Policy, PolicyWatcher
from app.settings import Settings
from app.ui import render_home


@dataclass
class AppState:
    settings: Settings
    champion: LoadedModel | None = None
    challenger: LoadedModel | None = None
    active: ActivePolicy = field(default_factory=ActivePolicy)
    startup_error: str | None = None
    warned_model_version: str | None = None

    @property
    def policy(self) -> Policy | None:
        return self.active.policy

    def not_ready_reason(self) -> str | None:
        if self.startup_error:
            return self.startup_error
        if self.champion is None:
            return "model not loaded"
        if self.policy is None:
            return "policy not loaded"
        return None


def _iso(dt) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = Settings.from_env()
        logs.log.configure(
            pod=settings.pod,
            build_tag=settings.build_tag,
            level=settings.log_level,
            logstash_host=settings.logstash_host,
            logstash_port=settings.logstash_port,
        )
        state = AppState(settings=settings)
        app.state.fraud = state

        if not settings.api_key:
            state.startup_error = "API_KEY is not set"
            logs.emit("error", level="ERROR", message=state.startup_error)
        try:
            state.champion = load_champion(settings.models_dir)
        except BundleError as exc:
            state.startup_error = state.startup_error or str(exc)
            logs.emit("error", level="ERROR", message=str(exc))
        challenger_version = read_pointer(settings.models_dir, "challenger")
        if challenger_version and state.champion and challenger_version != state.champion.version:
            try:
                state.challenger = load_bundle(settings.models_dir, challenger_version)
            except BundleError as exc:
                logs.emit("error", level="ERROR", message=f"challenger dropped: {exc}")

        def check_model_version(policy: Policy) -> None:
            if state.champion and policy.thresholds.model_version != state.champion.version:
                if state.warned_model_version != policy.thresholds.model_version:
                    state.warned_model_version = policy.thresholds.model_version
                    logs.emit(
                        "error",
                        level="WARNING",
                        policy_version=policy.version,
                        message=f"policy thresholds are for model {policy.thresholds.model_version}, "
                        f"champion is {state.champion.version}",
                    )
            else:
                state.warned_model_version = None

        def on_loaded(policy: Policy, previous: str | None) -> None:
            logs.emit("policy_reload", policy_version=policy.version, previous_version=previous)
            check_model_version(policy)

        def on_failed(error: str, version: str) -> None:
            logs.emit("policy_reload_failed", level="WARNING", policy_version=version, error=error)

        watcher = PolicyWatcher(
            settings.policy_path, settings.policy_poll_seconds, state.active, on_loaded, on_failed
        )
        watcher.check()
        watcher.start()
        for role, model in (("champion", state.champion), ("challenger", state.challenger)):
            if model is not None:
                logs.emit("model_loaded", model_version=model.version, role=role)
        try:
            yield
        finally:
            await watcher.stop()
            logs.log.stop()

    app = FastAPI(title="fraud-api", description="Real-time payment fraud decisioning", lifespan=lifespan)

    def state() -> AppState:
        return app.state.fraud

    def require_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
        expected = state().settings.api_key
        if not expected or not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="invalid or missing API key")

    def require_ready() -> AppState:
        s = state()
        reason = s.not_ready_reason()
        if reason:
            raise HTTPException(status_code=503, detail=f"not ready: {reason}")
        return s

    Ready = Annotated[AppState, Depends(require_ready)]

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        s = state()
        reason = s.not_ready_reason()
        body = {
            "status": "not_ready" if reason else "ready",
            "model_version": s.champion.version if s.champion else None,
            "challenger_version": s.challenger.version if s.challenger else None,
            "policy_version": s.policy.version if s.policy else None,
            "build_tag": s.settings.build_tag,
        }
        if reason:
            body["reason"] = reason
            return JSONResponse(status_code=503, content=body)
        return body

    @app.get("/", response_class=HTMLResponse)
    def home() -> str:
        s = state()
        return render_home(
            {
                "build_tag": s.settings.build_tag,
                "champion": s.champion.version if s.champion else None,
                "challenger": s.challenger.version if s.challenger else None,
                "policy_version": s.policy.version if s.policy else None,
            }
        )

    @app.post("/v1/score", dependencies=[Depends(require_key)])
    def score(req: ScoreRequest, s: Ready) -> dict:
        policy = s.policy  # one read: the whole request uses the same policy object
        result = score_request(req, s.champion, policy)
        r = result.response
        logs.emit(
            "score",
            txn_id=r["txn_id"],
            decision=r["decision"],
            fraud_probability=r["fraud_probability"],
            reasons=[x["code"] for x in r["reasons"]],
            rule_hit=r["rule_hit"],
            model_version=r["model_version"],
            policy_version=r["policy_version"],
            latency_ms=r["latency_ms"],
            txn_type=req.type,
            features=result.features,
        )
        return r

    @app.post("/v1/feedback", status_code=202, dependencies=[Depends(require_key)])
    def feedback(req: FeedbackRequest) -> dict:
        logs.emit("label", txn_id=req.txn_id, is_fraud=req.is_fraud)
        return {"status": "accepted", "txn_id": req.txn_id}

    @app.get("/v1/policy", dependencies=[Depends(require_key)])
    def policy_view(s: Ready) -> dict:
        p = s.policy
        return {
            "policy_version": p.version,
            "thresholds": p.thresholds.model_dump(),
            "hard_limits": dict(p.hard_limits),
            "blocklist_size": len(p.blocklist),
            "loaded_at": _iso(s.active.loaded_at),
        }

    return app


app = create_app()
