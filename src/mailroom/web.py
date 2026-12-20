"""Phone action page (tailnet only via `tailscale serve`): status overview, Send/Ignore buttons, draft viewer."""
from __future__ import annotations

import hmac
from html import escape
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse
from starlette.routing import Route

from .actions import Actions
from .settings import ACTION_PORT
from .store import Store

_NOT_FOUND = "Not found"

_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Mailroom draft</title>
<style>body{{font:16px system-ui;margin:1rem;max-width:40rem}}pre{{white-space:pre-wrap;background:#f3f3f3;
padding:.75rem;border-radius:6px}}button{{font-size:1rem;padding:.6rem 1.2rem;margin-right:.5rem}}
.meta{{color:#555}}</style></head><body>
<p class="meta">From <b>{mailbox}</b> to <b>{to}</b></p><h2>{subject}</h2>
<p class="meta">Why: {reason}</p><pre>{body}</pre>{controls}</body></html>"""


def build_action_app(actions: Actions, store: Store, paths=None, port: int = ACTION_PORT, *, status_token: str) -> Starlette:
    async def act(request: Request):
        p = request.path_params
        if p["verb"] == "send":
            result = actions.approve(p["id"], p["nonce"])
        elif p["verb"] == "ignore":
            result = actions.ignore(p["id"], p["nonce"])
        else:
            return PlainTextResponse(_NOT_FOUND, status_code=404)
        if request.headers.get("accept", "").startswith("text/html"):
            return HTMLResponse(f"<!doctype html><meta name=viewport content='width=device-width'>"
                                f"<p style='font:18px system-ui'>{escape(result)}</p>")
        return PlainTextResponse(result)

    async def draft(request: Request):
        p = request.path_params
        d = store.get_draft(p["id"])
        if d is None or not hmac.compare_digest(d.nonce.encode(), p["nonce"].encode()):
            return PlainTextResponse(_NOT_FOUND, status_code=404)
        if d.status == "pending":
            base = f"/act/{escape(d.id)}/{escape(d.nonce)}"
            controls = (f"<form method=post action='{base}/send' style='display:inline'><button>Send</button></form>"
                        f"<form method=post action='{base}/ignore' style='display:inline'>"
                        f"<button>Ignore</button></form>")
        else:
            controls = f"<p><b>{escape(d.status)}</b></p>"
        return HTMLResponse(_PAGE.format(mailbox=escape(d.mailbox), to=escape(d.to), subject=escape(d.subject),
                                         reason=escape(d.reason), body=escape(d.body), controls=controls))

    async def status(request: Request):
        # Every local OS user can connect to loopback. Never expose approval links
        # or mailbox metadata to another account without this instance's key.
        key = request.query_params.get("key", "")
        if not hmac.compare_digest(key.encode(), status_token.encode()):
            return PlainTextResponse("Open the private phone overview link from Mailroom Settings.", status_code=401)
        return HTMLResponse(status_html(actions, store, paths), headers={"Cache-Control": "no-store",
                                                                        "Referrer-Policy": "no-referrer"})

    app = Starlette(routes=[
        Route("/", status, methods=["GET"]),
        Route("/act/{id}/{nonce}/{verb}", act, methods=["POST"]),
        Route("/draft/{id}/{nonce}", draft, methods=["GET"]),
    ])

    async def guard_host(request: Request, call_next):
        # The status page contains draft approval links. Reject DNS rebinding
        # from foreign websites, while allowing the configured Tailscale proxy.
        hosts = {"127.0.0.1", "localhost", f"127.0.0.1:{port}", f"localhost:{port}"}
        if actions.notifier.action_base:
            tailnet = urlsplit(actions.notifier.action_base)
            hosts.update((tailnet.netloc.lower(), tailnet.hostname or ""))
        if request.headers.get("host", "").lower() not in hosts:
            return PlainTextResponse("bad host", status_code=400)
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=guard_host)
    return app


_STATUS = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60">
<title>Mailroom</title>
<style>body{{font:15px system-ui;margin:1rem;max-width:52rem}}table{{border-collapse:collapse;width:100%;margin-bottom:1.5rem}}
td,th{{text-align:left;padding:.35rem .5rem;border-bottom:1px solid #e3e3e3;vertical-align:top}}
th{{font-weight:600;color:#555}}.pill{{display:inline-block;padding:.1rem .5rem;border-radius:1rem;background:#eee}}
.warn{{background:#fde8e8;color:#8a1c1c}}.ok{{background:#e6f4ea;color:#1e5b2e}}.meta{{color:#666}}
.stats span{{margin-right:1.5rem}}</style></head><body>
<h1>Mailroom</h1>
<p class="stats"><span class="pill {wclass}">Watcher: {watcher}</span><span>Pending drafts: <b>{ndrafts}</b></span>
<span>Sent today: <b>{sends}</b> (auto: {auto})</span></p>
{paused}
<h2>Pending drafts</h2>{drafts}
<h2>Mailboxes</h2>{boxes}
<h2>Recent sends</h2>{recent}
<p class="meta">Updated {now}. Refreshes every minute.</p></body></html>"""


def _ago(dt, now) -> str:
    s = max(0, int((now - dt).total_seconds()))
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def _table(head: list[str], rows: list[list[str]], empty: str) -> str:
    if not rows:
        return f'<p class="meta">{escape(empty)}</p>'
    h = "".join(f"<th>{escape(c)}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)  # cells pre-escaped
    return f"<table><tr>{h}</tr>{b}</table>"


def status_data(actions: Actions, store: Store, paused_flag: bool) -> dict:
    """Plain values for the status views. Callers escape everything (it includes mail text)."""
    now = store.now()
    rules = actions.rules()
    boxes = []
    for m in sorted(actions.registry.mailboxes(), key=lambda m: (m.address.split("@")[1], m.address)):
        r = rules.for_mailbox(m.address)
        auto = r.mode == "auto"
        boxes.append({"address": m.address, "domain": m.address.split("@")[1], "auto": auto,
                      "rules": [a.name for a in r.auto_rules],
                      "today": f"{store.auto_sends_today(m.address)} / {r.daily_auto_cap}" if auto else "–"})
    return {
        "watcher_paused": paused_flag, "now": now.astimezone().strftime("%H:%M:%S"),
        "sends_today": store.sends_today(), "auto_today": store.auto_sends_today(None),
        "paused": sorted(actions.registry.paused().items()),
        "drafts": [{"id": d.id, "nonce": d.nonce, "mailbox": d.mailbox, "to": d.to, "subject": d.subject,
                    "reason": d.reason, "age": _ago(d.created_at, now)} for d in store.list_drafts("pending")],
        "boxes": boxes,
        "recent": [{"age": _ago(x["at"], now), "mailbox": x["mailbox"], "to": x["to"], "subject": x["subject"],
                    "how": f"auto: {x['rule']}" if x["auto"] else "you / agent"} for x in store.recent_sends(20)],
    }


def status_html(actions: Actions, store: Store, paths) -> str:
    """Read-only overview for the action port. Every value from mail or config is escaped."""
    d = status_data(actions, store, paths is not None and (paths.state_dir / "paused").exists())
    paused = ""
    if d["paused"]:
        items = "".join(f"<li><b>{escape(a)}</b>: {escape(why)} (open Mailroom → Accounts to fix it)</li>"
                        for a, why in d["paused"])
        paused = f'<div class="pill warn" style="display:block;border-radius:6px"><b>Paused accounts</b><ul>{items}</ul></div>'
    drafts = [[escape(x["mailbox"]), escape(x["to"]), escape(x["subject"]), escape(x["reason"]), escape(x["age"]),
               f'<a href="/draft/{escape(x["id"])}/{escape(x["nonce"])}">Open</a>'] for x in d["drafts"]]
    boxes = [[escape(b["address"]), escape(b["domain"]),
              (f'<span class="pill ok">auto</span> {escape(", ".join(b["rules"]) or "no rules")}' if b["auto"]
               else '<span class="pill">drafts only</span>'), escape(b["today"])] for b in d["boxes"]]
    recent = [[escape(x["age"]), escape(x["mailbox"]), escape(x["to"]), escape(x["subject"]), escape(x["how"])]
              for x in d["recent"]]
    return _STATUS.format(
        watcher="paused" if d["watcher_paused"] else "active", wclass="warn" if d["watcher_paused"] else "ok",
        ndrafts=len(drafts), sends=d["sends_today"], auto=d["auto_today"], paused=paused,
        drafts=_table(["Mailbox", "To", "Subject", "Why", "Age", ""], drafts, "Nothing waiting."),
        boxes=_table(["Address", "Domain", "Mode", "Auto today / cap"], boxes,
                     "No mailboxes yet. Open Mailroom → Accounts to add one."),
        recent=_table(["When", "From", "To", "Subject", "How"], recent, "Nothing sent yet."),
        now=escape(d["now"]))
