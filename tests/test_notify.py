import json

import httpx

from mailroom.notify import Notifier


def test_notifier_posts_json_with_priority_and_truncation():
    seen = {}

    def h(req):
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx.Response(200)

    n = Notifier("topic123", action_base="https://a", transport=httpx.MockTransport(h))
    n.send("t", "m" * 500, "high", [{"action": "view", "label": "Open", "url": "https://a/x"}])
    assert seen["url"] == "https://ntfy.sh/"
    b = seen["body"]
    assert b["topic"] == "topic123" and b["priority"] == 4 and len(b["message"]) == 300
    assert b["actions"][0]["label"] == "Open"


def test_notifier_failure_does_not_raise():
    def h(req):
        raise httpx.ConnectError("down")

    Notifier("t", action_base="https://a", transport=httpx.MockTransport(h)).send("t", "m")
