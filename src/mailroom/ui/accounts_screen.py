"""Accounts: add (detect → test login → save), edit, re-enter password, remove.

Secrets go from the form straight to a login test and then the keyring. They are never put back into a page.
"""
from __future__ import annotations

from dataclasses import replace

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Route

from ..accounts import Account, ServerSettings
from ..autoconfig import Detected, detect
from ..errors import AuthError, MailError
from ..hostinger import HostingerClient
from .screens import flash

ERRORS = {
    "wrong_password": "That password didn't work. Check it and try again.",
    "gmail_app_password": ("Gmail didn't accept that password. Gmail needs an app password, not your normal "
                           "password: turn on 2-Step Verification, then create one at myaccount.google.com/apppasswords."),
    "unreachable": "Couldn't reach the mail server. Check the server settings below, or try again in a minute.",
    "token_rejected": "Hostinger rejected that token. Create a new one in hPanel and paste it here.",
    "token_domain": "That token belongs to a different domain than this address.",
    "cap": "You've reached the limit of 200 accounts.",
    "invalid": "Some settings aren't valid. Check the server names, ports and security.",
    "missing": "Enter the password (or token) to continue.",
}


def _default_detect(address: str) -> Detected:
    with httpx.Client() as http:
        return detect(address, http)


def _default_imap(account, password):
    from ..imap_provider import ImapSmtpProvider
    return ImapSmtpProvider(account, password)


def routes(ui, page, action) -> list:
    core = ui.core
    detect_fn = lambda a: getattr(core, "detect", _default_detect)(a)  # noqa: E731
    make_imap = lambda a, p: getattr(core, "make_imap", _default_imap)(a, p)  # noqa: E731
    make_host = lambda t: getattr(core, "make_hostinger", HostingerClient)(t)  # noqa: E731

    def form_account(form, address: str) -> Account:
        def srv(prefix):
            return ServerSettings(str(form.get(f"{prefix}_host", "")).strip().lower(),
                                  int(form.get(f"{prefix}_port") or 0), str(form.get(f"{prefix}_security", "ssl")))
        return Account(id=address, kind="imap", address=address,
                       display_name=str(form.get("display_name", "")).strip()[:100],
                       username=str(form.get("username", "")).strip() or address, imap=srv("imap"), smtp=srv("smtp"))

    def test_imap(account: Account, password: str) -> str | None:
        """Log in with these settings. Returns an error code, or None when it worked."""
        client = None
        try:
            client = make_imap(account, password)
            client.me()
            return None
        except AuthError:
            return "gmail_app_password" if account.imap.host == "imap.gmail.com" else "wrong_password"
        except (MailError, OSError):
            return "unreachable"
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass

    def account_rows():
        paused = core.registry.paused()
        rows = []
        for a in core.accounts.list():
            rows.append({"id": a.id, "address": a.address, "kind": "Hostinger token" if a.kind == "hostinger" else "Password",
                         "name": a.display_name, "problem": paused.get(a.id)})
        return rows

    def step2(request, address, det: Detected, error: str = "", form=None, status=200):
        return ui.render(request, "account_add.html", status=status, address=address, det=det,
                         error=ERRORS.get(error, ""), f=form or {})

    @page
    async def accounts(request: Request):
        return ui.render(request, "accounts.html", rows=account_rows(), **flash(request))

    @page
    async def add(request: Request):
        return ui.render(request, "account_add.html", address="", det=None, error="", f={})

    @action
    async def add_detect(request: Request, form):
        address = str(form.get("address", "")).strip().lower()
        try:
            det = await run_in_threadpool(detect_fn, address)
        except ValueError:
            return ui.render(request, "account_add.html", address=address, det=None,
                             error="That doesn't look like an email address.", f={})
        return step2(request, address, det)

    @action
    async def add_save(request: Request, form):
        address = str(form.get("address", "")).strip().lower()
        method = form.get("method", "imap")
        safe = {k: v for k, v in form.items() if k not in ("password", "token", "csrf")}
        if method == "hostinger":
            token = str(form.get("token", "")).strip()
            det = Detected(address, ["hostinger", "imap"])
            if not token:
                return step2(request, address, det, "missing", safe)
            domain = address.split("@")[-1]
            try:
                _, boxes = await run_in_threadpool(lambda: make_host(token).me())
            except AuthError:
                return step2(request, address, det, "token_rejected", safe)
            except MailError:
                return step2(request, address, det, "unreachable", safe)
            if boxes and not any(b.address.lower().endswith("@" + domain) for b in boxes):
                return step2(request, address, det, "token_domain", safe)
            try:
                core.accounts.add(Account(id=domain, kind="hostinger", address=domain), token)
            except ValueError:
                return step2(request, address, det, "cap", safe)
        else:
            password = str(form.get("password", ""))
            try:
                acc = form_account(form, address)
            except (TypeError, ValueError):
                return step2(request, address, Detected(address, ["imap"]), "invalid", safe)
            det = Detected(address, ["imap"], acc.imap, acc.smtp, acc.username,
                           note="gmail_app_password" if acc.imap.host == "imap.gmail.com" else "")
            if not password:
                return step2(request, address, det, "missing", safe)
            from ..accounts import MAX_ACCOUNTS
            if len(core.accounts.list()) >= MAX_ACCOUNTS:
                return step2(request, address, det, "cap", safe)
            try:
                from ..accounts import _normalize
                acc = _normalize(acc)
            except ValueError:
                return step2(request, address, det, "invalid", safe)
            err = await run_in_threadpool(test_imap, acc, password)
            if err:
                return step2(request, address, det, err, safe)
            try:
                core.accounts.add(acc, password)
            except ValueError as e:
                return step2(request, address, det, "cap" if "too many" in str(e) else "invalid", safe)
        await run_in_threadpool(core.reload_accounts)
        return RedirectResponse("/accounts?msg=added", status_code=303)

    def _acc(request):
        return core.accounts.get(request.path_params["id"])

    @page
    async def edit(request: Request):
        acc = _acc(request)
        if acc is None:
            return PlainTextResponse("Not found", status_code=404)
        return ui.render(request, "account_edit.html", acc=acc, error="", problem=core.registry.paused().get(acc.id))

    @action
    async def edit_save(request: Request, form):
        acc = _acc(request)
        if acc is None:
            return PlainTextResponse("Not found", status_code=404)
        new_secret = str(form.get("password", "") or form.get("token", "")).strip("\n")
        if acc.kind == "hostinger":
            if new_secret:
                try:
                    await run_in_threadpool(lambda: make_host(new_secret).me())
                except AuthError:
                    return ui.render(request, "account_edit.html", acc=acc, error=ERRORS["token_rejected"], problem=None)
                except MailError:
                    return ui.render(request, "account_edit.html", acc=acc, error=ERRORS["unreachable"], problem=None)
                core.accounts.set_secret(acc, new_secret)
        else:
            try:
                updated = form_account(form, acc.address)
                from ..accounts import _normalize
                updated = _normalize(updated)
            except (TypeError, ValueError):
                return ui.render(request, "account_edit.html", acc=acc, error=ERRORS["invalid"], problem=None)
            changed_servers = (updated.imap, updated.smtp, updated.username) != (acc.imap, acc.smtp, acc.username)
            if new_secret or changed_servers:
                secret = new_secret or core.accounts.secret(acc) or ""
                err = await run_in_threadpool(test_imap, updated, secret)
                if err:
                    return ui.render(request, "account_edit.html", acc=acc, error=ERRORS[err], problem=None)
                if new_secret:
                    core.accounts.set_secret(acc, new_secret)
            core.accounts.update(updated)
        await run_in_threadpool(core.reload_accounts)
        return RedirectResponse("/accounts?msg=updated", status_code=303)

    @page
    async def remove_confirm(request: Request):
        acc = _acc(request)
        if acc is None:
            return PlainTextResponse("Not found", status_code=404)
        return ui.render(request, "account_remove.html", acc=acc)

    @action
    async def remove(request: Request, form):
        acc = _acc(request)
        if acc is None:
            return PlainTextResponse("Not found", status_code=404)
        core.accounts.remove(acc.id)
        core.store.discard_triage_account(acc.address, domain=acc.kind == "hostinger")
        await run_in_threadpool(core.reload_accounts)
        return RedirectResponse("/accounts?msg=removed", status_code=303)

    return [
        Route("/accounts", accounts),
        Route("/accounts/add", add),
        Route("/accounts/add/detect", add_detect, methods=["POST"]),
        Route("/accounts/add/save", add_save, methods=["POST"]),
        Route("/accounts/{id}/edit", edit),
        Route("/accounts/{id}/edit", edit_save, methods=["POST"]),
        Route("/accounts/{id}/remove", remove_confirm),
        Route("/accounts/{id}/remove", remove, methods=["POST"]),
    ]
