import shutil
import socket
import subprocess
import time
import uuid

import pytest


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def greenmail():
    """A throwaway GreenMail server (plaintext IMAP/SMTP on 127.0.0.1). Skips when Docker is missing."""
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    imap, smtp = _free_port(), _free_port()
    name = f"mailroom-gm-{uuid.uuid4().hex[:8]}"
    r = subprocess.run(["docker", "run", "--rm", "-d", "--name", name, "-e",
                        "GREENMAIL_OPTS=-Dgreenmail.setup.test.all -Dgreenmail.hostname=0.0.0.0 "
                        "-Dgreenmail.users=ann:pw@a.test,bob:pw@b.test -Dgreenmail.users.login=email", "-p", f"127.0.0.1:{imap}:3143", "-p", f"127.0.0.1:{smtp}:3025",
                        "greenmail/standalone:2.1.3"], capture_output=True, text=True)
    if r.returncode:
        pytest.skip(f"greenmail did not start: {r.stderr[:200]}")
    try:
        import imapclient
        deadline = time.time() + 40
        while time.time() < deadline:   # ready once a configured user can log in
            try:
                c = imapclient.IMAPClient("127.0.0.1", imap, ssl=False, timeout=2)
                c.login("ann@a.test", "pw")
                c.logout()
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        yield {"imap": imap, "smtp": smtp}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
