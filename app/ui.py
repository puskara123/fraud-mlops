"""Home page. UI_BANNER is the visible change we push during the demo (decision D16)."""

from collections.abc import Mapping
from html import escape

UI_BANNER = "Fraud Decisioning Platform"


def _show(value: object) -> str:
    return "none" if value in (None, "") else escape(str(value))


def render_home(state: Mapping[str, object]) -> str:
    """Plain HTML, no JavaScript. `state` keys: build_tag, champion, challenger, policy_version."""
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{escape(UI_BANNER)}</title></head>
<body>
<h1>{escape(UI_BANNER)}</h1>
<p>Build tag: <code>{_show(state.get("build_tag"))}</code></p>
<p>Champion model: <code>{_show(state.get("champion"))}</code></p>
<p>Challenger model: <code>{_show(state.get("challenger"))}</code></p>
<p>Policy version: <code>{_show(state.get("policy_version"))}</code></p>
<p><a href="/docs">API docs</a></p>
</body>
</html>
"""
