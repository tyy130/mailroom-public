"""Shared test doubles."""
from dataclasses import replace

from mailroom.hostinger import Address, AuthError, GuardHeaders, MailboxRef, Message


class FakeClient:
    def __init__(self, order="OR1", boxes=(("AC1", "support@x.com"),), fail_me=None):
        self.order = order
        self.boxes = [MailboxRef(r, a) for r, a in boxes]
        self.fail_me = fail_me
        self.sent = []
        self.flags = []
        self.messages = {}   # (mbx, folder, uid) -> Message
        self.headers = {}    # (mbx, folder, uid) -> GuardHeaders
        self.text = {}
        self.inbox = {}      # mbx -> list[Message] newest first
        self.list_calls = []
        self.list_error = None

    def me(self):
        if self.fail_me:
            raise self.fail_me
        return self.order, self.boxes

    def add(self, mbx, uid, sender="ann@b.com", subject="Hi", headers=None, folder="INBOX", **kw):
        m = Message(uid=uid, folder=folder, date="", subject=subject, sender=Address("Ann", sender),
                    message_id=f"<m{uid}@b.com>", **kw)
        self.messages[(mbx, folder, uid)] = m
        self.headers[(mbx, folder, uid)] = headers or GuardHeaders()
        self.text[(mbx, folder, uid)] = f"body of {uid}"
        self.inbox.setdefault(mbx, []).insert(0, m)
        return m

    def list_messages(self, mbx, folder="INBOX", per_page=10, sort="-uid", page=1):
        self.list_calls.append(mbx)
        if self.list_error:
            raise self.list_error
        return sorted(self.inbox.get(mbx, []), key=lambda m: -m.uid)[:per_page]

    def get_message(self, mbx, folder, uid):
        return self.messages[(mbx, folder, uid)]

    def get_text(self, mbx, folder, uid):
        return self.text[(mbx, folder, uid)]

    def get_guard_headers(self, mbx, folder, uid):
        return self.headers[(mbx, folder, uid)]

    def send(self, mbx, to, subject, text, cc=None, bcc=None, in_reply_to=None, display_name=None):
        self.sent.append(dict(mbx=mbx, to=list(to), subject=subject, text=text, cc=cc, bcc=bcc,
                              in_reply_to=in_reply_to))

    def set_flags(self, mbx, folder, uid, add=None, remove=None):
        self.flags.append((mbx, folder, uid, add, remove))

    def search(self, mbx, folder, criteria):
        return list(self.inbox.get(mbx, []))

    def move(self, mbx, folder, uid, target):
        pass


class FakeNotifier:
    def __init__(self):
        self.sent = []
        self.action_base = "https://mailroom.example.test:8738"

    def send(self, title, message, priority="default", actions=()):
        self.sent.append(dict(title=title, message=message, priority=priority, actions=list(actions)))
        return True
