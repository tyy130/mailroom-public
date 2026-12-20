"""Screens: home and drafts (this file), accounts and settings (their own modules)."""
from __future__ import annotations

from datetime import datetime

from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Route

from ..web import status_data
from ..triage import FAILURE_HELP

# Only these codes can be shown from a ?msg= parameter; free text never comes from the URL.
MESSAGES = {
    "sent": ("Sent.", "ok"), "handled": ("That draft was already handled.", "warn"),
    "failed": ("The mail server refused it. The draft is still waiting.", "warn"),
    "unknown": ("Send status unknown. Check your Sent folder before trying again.", "warn"),
    "ignored": ("Ignored.", "ok"), "saved": ("Saved.", "ok"), "paused": ("Watcher paused.", "ok"),
    "resumed": ("Watcher running.", "ok"), "added": ("Account added.", "ok"), "removed": ("Account removed.", "ok"),
    "updated": ("Account updated.", "ok"), "settings": ("Settings saved.", "ok"),
    "restart": ("Saved. Some changes take effect after you restart Mailroom.", "ok"),
    "test_sent": ("Test alert sent.", "ok"), "test_failed": ("Test alert failed. Check the topic.", "warn"),
    "triage_retry": ("Retry queued. Mailroom will try the unfinished messages again.", "ok"),
}
_RESULT = {"sent": "sent", "already handled": "handled", "send failed": "failed", "ignored": "ignored"}


def flash(request: Request) -> dict:
    m = MESSAGES.get(request.query_params.get("msg", ""))
    return {"message": m[0], "message_kind": m[1]} if m else {}


def routes(ui, page, action) -> list:
    core = ui.core

    @page
    async def home(request: Request):
        if not core.accounts.list() and not request.query_params.get("skip") and core.status == "running":
            return RedirectResponse("/welcome", status_code=303)
        d = status_data(core.actions, core.store, core.watcher_paused())
        triage = core.store.triage_status()
        triage["help"] = FAILURE_HELP.get(triage["error"], "")
        triage["next_retry"] = datetime.fromtimestamp(triage["retry_at"]).strftime("%b %d, %H:%M") if triage["retry_at"] else ""
        triage["enabled"] = core.settings.resolved_engine() != "off"
        return ui.render(request, "home.html", s=d, core_status=core.status, triage=triage, **flash(request))

    def _draft_or_404(request):
        return core.store.get_draft(request.path_params["id"])

    @page
    async def draft(request: Request):
        d = _draft_or_404(request)
        if d is None:
            return PlainTextResponse("Not found", status_code=404)
        return ui.render(request, "draft.html", d=d, **flash(request))

    @action
    async def draft_send(request: Request, form):
        d = _draft_or_404(request)
        if d is None:
            return PlainTextResponse("Not found", status_code=404)
        body = form.get("body")
        if body is not None and d.status == "pending" and str(body) != d.body:
            core.store.update_draft_body(d.id, str(body))
        result = core.actions.approve(d.id, d.nonce)
        return RedirectResponse(f"/?msg={_RESULT.get(result, 'unknown')}", status_code=303)

    @action
    async def draft_save(request: Request, form):
        d = _draft_or_404(request)
        if d is None:
            return PlainTextResponse("Not found", status_code=404)
        if d.status == "pending":
            core.store.update_draft_body(d.id, str(form.get("body", d.body)))
        return RedirectResponse(f"/drafts/{d.id}?msg=saved", status_code=303)

    @action
    async def draft_ignore(request: Request, form):
        d = _draft_or_404(request)
        if d is None:
            return PlainTextResponse("Not found", status_code=404)
        result = core.actions.ignore(d.id, d.nonce)
        return RedirectResponse(f"/?msg={_RESULT.get(result, 'handled')}", status_code=303)

    @action
    async def pause(request: Request, form):
        core.pause_watcher()
        return RedirectResponse("/?msg=paused", status_code=303)

    @action
    async def resume(request: Request, form):
        core.resume_watcher()
        return RedirectResponse("/?msg=resumed", status_code=303)

    @action
    async def retry_triage(request: Request, form):
        core.retry_triage()
        return RedirectResponse("/?msg=triage_retry", status_code=303)

    out = [
        Route("/", home),
        Route("/drafts/{id}", draft),
        Route("/drafts/{id}/send", draft_send, methods=["POST"]),
        Route("/drafts/{id}/save", draft_save, methods=["POST"]),
        Route("/drafts/{id}/ignore", draft_ignore, methods=["POST"]),
        Route("/watcher/pause", pause, methods=["POST"]),
        Route("/watcher/resume", resume, methods=["POST"]),
        Route("/watcher/retry", retry_triage, methods=["POST"]),
    ]
    from . import accounts_screen, settings_screen
    return out + accounts_screen.routes(ui, page, action) + settings_screen.routes(ui, page, action)
