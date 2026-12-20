"""Settings screen and the first-run welcome."""
from __future__ import annotations

import re
import shutil

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.routing import Route

from ..settings import ENGINES
from .screens import flash

TOPIC = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def routes(ui, page, action) -> list:
    core = ui.core

    def render(request, error="", status=200, s=None):
        return ui.render(request, "settings.html", status=status, s=s or core.settings, error=error,
                         claude_found=bool(shutil.which("claude")), tailscale_found=bool(shutil.which("tailscale")),
                         phone_status_url=getattr(core, "phone_status_url", ""),
                         **flash(request))

    @page
    async def settings(request: Request):
        return render(request)

    @action
    async def save(request: Request, form):
        engine = str(form.get("triage_engine", "auto"))
        model = str(form.get("triage_model", core.settings.triage_model))
        topic = str(form.get("ntfy_topic", "")).strip()
        try:
            poll = int(form.get("poll_seconds", 120))
        except ValueError:
            poll = -1
        if engine not in ENGINES:
            return render(request, "Pick a triage option.")
        if model not in ("haiku", "sonnet", core.settings.triage_model):
            return render(request, "Pick a background triage model.")
        if not 60 <= poll <= 3600:
            return render(request, "How often to check must be between 60 and 3600 seconds (1 minute to 1 hour).")
        if topic and not TOPIC.match(topic):
            return render(request, "The alert topic can only use letters, numbers, - and _, 6 to 64 characters.")
        s = core.settings.with_(triage_engine=engine, triage_model=model, poll_seconds=poll, ntfy_topic=topic or None,
                                phone_actions=bool(form.get("phone_actions")))
        await run_in_threadpool(core.apply_settings, s)
        return RedirectResponse("/settings?msg=settings", status_code=303)

    @action
    async def test_alert(request: Request, form):
        ok = await run_in_threadpool(core.notifier.send, "Mailroom", "Test alert: phone alerts are working.")
        return RedirectResponse(f"/settings?msg={'test_sent' if ok else 'test_failed'}", status_code=303)

    @page
    async def welcome(request: Request):
        return ui.render(request, "welcome.html")

    return [
        Route("/settings", settings),
        Route("/settings", save, methods=["POST"]),
        Route("/settings/test-alert", test_alert, methods=["POST"]),
        Route("/welcome", welcome),
    ]
