"""Placeholder service (CP2 step 0).

Exposes exactly the three routes of contracts/image.md so the delivery pipeline can be
built and proven before the real decisioning API exists. Replaced in CP2.
"""

import os

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from app.ui import render_home

app = FastAPI(title="fraud-api (placeholder)")


def _build_tag() -> str:
    return os.environ.get("BUILD_TAG", "dev")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str | None]:
    return {
        "status": "ready",
        "model_version": None,
        "challenger_version": None,
        "policy_version": None,
        "build_tag": _build_tag(),
    }


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return render_home(
        {
            "build_tag": _build_tag(),
            "champion": None,
            "challenger": None,
            "policy_version": None,
        }
    )
