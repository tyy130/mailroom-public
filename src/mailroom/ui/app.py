"""The UI server. Every page needs a session (from a one-time link the app opens); every POST needs CSRF."""
from __future__ import annotations

import functools
import hmac
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .auth import LoginLinks, Sessions

HERE = Path(__file__).parent
COOKIE = "mr_session"
_env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))


class UI:
    def __init__(self, core, links: LoginLinks, sessions: Sessions, port: int):
        self.core, self.links, self.sessions, self.port = core, links, sessions, port
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def render(self, request: Request, template: str, status: int = 200, **ctx) -> HTMLResponse:
        csrf = self.sessions.check(request.cookies.get(COOKIE)) or ""
        html = _env.get_template(template).render(request=request, csrf=csrf, path=request.url.path, **ctx)
        return HTMLResponse(html, status_code=status)

    def locked(self, request: Request, status: int = 401) -> HTMLResponse:
        html = _env.get_template("locked.html").render(request=request, csrf="", path="")
        return HTMLResponse(html, status_code=status)


class HostGuard:
    """Refuse any Host but our own (DNS-rebinding defence)."""

    def __init__(self, app, hosts: set[str]):
        self.app, self.hosts = app, hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            host = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"host"), "")
            if host not in self.hosts:
                return await PlainTextResponse("bad host", status_code=400)(scope, receive, send)
        return await self.app(scope, receive, send)


def page(ui: UI):
    """GET handler wrapper: needs a valid session."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(request: Request):
            if not ui.sessions.check(request.cookies.get(COOKIE)):
                return ui.locked(request)
            return await fn(request)
        return wrapper
    return deco


def action(ui: UI):
    """POST handler wrapper: needs a session, a matching CSRF token and (if sent) our own Origin."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(request: Request):
            csrf = ui.sessions.check(request.cookies.get(COOKIE))
            if not csrf:
                return ui.locked(request, 403)
            origin = request.headers.get("origin")
            if origin is not None and origin not in ui.origins:
                return PlainTextResponse("forbidden", status_code=403)
            form = await request.form()
            if not hmac.compare_digest(str(form.get("csrf", "")).encode(), csrf.encode()):
                return PlainTextResponse("forbidden", status_code=403)
            return await fn(request, form)
        return wrapper
    return deco


def build_ui_app(core, links: LoginLinks, sessions: Sessions, port: int = 8736, test_routes: bool = False):
    ui = UI(core, links, sessions, port)

    async def login(request: Request):
        if not links.redeem(request.path_params["token"]):
            return ui.locked(request)
        sid, _ = sessions.create()
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, sid, httponly=True, samesite="strict", path="/", max_age=int(sessions.ttl))
        return r

    routes = [Route("/login/{token}", login), Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
              Mount("/assets", StaticFiles(directory=HERE.parent / "assets"), name="assets")]

    from . import screens
    routes += screens.routes(ui, page(ui), action(ui))

    if test_routes:
        @page(ui)
        async def t_get(request):
            return JSONResponse({"csrf": sessions.check(request.cookies.get(COOKIE))})

        @action(ui)
        async def t_post(request, form):
            return Response("ok")

        routes += [Route("/_test", t_get), Route("/_test", t_post, methods=["POST"])]

    return HostGuard(Starlette(routes=routes), ui.hosts)
