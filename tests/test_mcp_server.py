import asyncio

import keyring
import pytest
from starlette.testclient import TestClient

from mailroom import keystore
from mailroom.actions import Actions
from mailroom.config import AutoRule, MailboxRules, Paths, Rules
from mailroom.mcp_server import TriageScope, build_mcp_app, build_servers
from mailroom.registry import Registry
from mailroom.store import Store
from tests.fakes import FakeClient, FakeNotifier
from tests.test_keystore import MemKeyring

WATCHER_TOOLS = {"read_message", "classify", "propose_draft", "auto_reply", "list_rules"}


@pytest.fixture
def env(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    keystore.store_token(paths, "x.com", "T-x")
    client = FakeClient(boxes=(("AC1", "support@x.com"),))
    client.add("AC1", 3, subject="Hours?")
    reg = Registry(paths, client_factory=lambda tok: client)
    reg.load()
    rules = Rules(mailboxes={"support@x.com": MailboxRules(
        "support@x.com", mode="auto", auto_rules=[AutoRule("hours", "asks about hours", "any")])})
    store = Store(tmp_path / "m.db")
    actions = Actions(reg, store, lambda: rules, FakeNotifier())
    return actions, reg, store, client


def tool_names(server):
    return {t.name for t in asyncio.run(server.list_tools())}


def call(server, name, **args):
    return asyncio.run(server.call_tool(name, args))


def text_of(result):
    return " ".join(c.text for c in result.content if getattr(c, "text", None))


def test_watcher_tool_list_exact(env):
    _, watcher = build_servers(*env[:3])
    assert tool_names(watcher) == WATCHER_TOOLS


def test_interactive_has_send_watcher_does_not(env):
    interactive, watcher = build_servers(*env[:3])
    assert {"send_email", "reply"} <= tool_names(interactive)
    assert not ({"send_email", "reply", "move_message", "set_flags", "edit_draft"} & tool_names(watcher))


def test_watcher_auto_reply_goes_through_guards(env):
    scope = TriageScope()
    scope.set([("support@x.com", 3)])
    _, watcher = build_servers(*env[:3], scope)
    r = call(watcher, "auto_reply", mailbox="support@x.com", uid=3, body="9-5", rule="hours")
    assert "sent" in text_of(r)
    r = call(watcher, "auto_reply", mailbox="support@x.com", uid=3, body="again", rule="hours")
    assert "already handled" in text_of(r)
    assert len(env[3].sent) == 1


def test_read_message_marks_content_untrusted(env):
    scope = TriageScope()
    scope.set([("support@x.com", 3)])
    _, watcher = build_servers(*env[:3], scope)
    out = text_of(call(watcher, "read_message", mailbox="support@x.com", uid=3))
    assert "body of 3" in out and "untrusted" in out.lower()


def test_tool_error_hides_internals(env):
    interactive, _ = build_servers(*env[:3])
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError) as ei:
        call(interactive, "list_messages", mailbox="nobody@x.com")
    assert str(ei.value) .endswith("mailbox not found")
    assert "T-x" not in str(ei.value) and "Traceback" not in str(ei.value)


def test_wrong_token_401_on_each_endpoint(env):
    app = build_mcp_app(*env[:3], interactive_token="I-tok", watcher_token="W-tok")
    with TestClient(app, base_url="http://127.0.0.1:8737") as c:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert c.post("/mcp", json=body, headers={"Authorization": "Bearer W-tok"}).status_code == 401
        assert c.post("/mcp/watcher", json=body, headers={"Authorization": "Bearer I-tok"}).status_code == 401
        assert c.post("/mcp", json=body).status_code == 401
        assert c.post("/mcp", json=body, headers={"Authorization": "Bearer I-tok"}).status_code != 401
        assert c.post("/mcp/watcher", json=body, headers={"Authorization": "Bearer W-tok"}).status_code != 401
        assert c.get("/other").status_code in (401, 404)


def test_http_tools_list_roundtrip(env):
    app = build_mcp_app(*env[:3], interactive_token="I-tok", watcher_token="W-tok")
    hdr = {"Authorization": "Bearer W-tok", "Accept": "application/json, text/event-stream"}
    with TestClient(app, base_url="http://127.0.0.1:8737") as c:
        init = c.post("/mcp/watcher", headers=hdr, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}})
        assert init.status_code == 200, init.text
        r = c.post("/mcp/watcher", headers={**hdr, "MCP-Protocol-Version": "2025-06-18"},
                   json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert r.status_code == 200, r.text
        assert {t["name"] for t in r.json()["result"]["tools"]} == WATCHER_TOOLS
