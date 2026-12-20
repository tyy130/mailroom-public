#!/usr/bin/env bash
# Install the package in Ubuntu 24.04 and exercise separate Linux profiles.
set -euo pipefail
cd "$(dirname "$0")/../.."
deb=$(ls -t dist/mailroom_*_amd64.deb 2>/dev/null | head -1 || true)
[ -n "$deb" ] || { echo "FAIL: no .deb in dist/ (run packaging/linux/build-deb.sh)"; exit 1; }
docker run --rm -i -v "$PWD/dist:/dist:ro" ubuntu:24.04 bash -s -- "$(basename "$deb")" <<'CONTAINER'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null
apt-get install -y -qq "/dist/$1" curl python3-httptools python3-brotli >/dev/null
# Mint 22 has an optional system websockets build without the API uvicorn expects.
mkdir -p /usr/lib/python3/dist-packages/websockets
touch /usr/lib/python3/dist-packages/websockets/__init__.py /usr/lib/python3/dist-packages/websockets/server.py
mailroom --help >/dev/null
test -f /usr/share/applications/mailroom.desktop
test -f /etc/xdg/autostart/mailroom.desktop
test -f /usr/share/icons/hicolor/scalable/apps/mailroom.svg
cat > /tmp/check-mailroom.py <<'PYTHON'
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, "/opt/mailroom/lib")
import httpx
from mailroom import control, keystore
from mailroom.config import Paths
from mailroom.settings import load_settings

expected = int(sys.argv[1])
paths = Paths.default()
sock = control.socket_path()
for _ in range(40):
    if control.ask(sock, "ping", timeout=.5) == "pong":
        break
    time.sleep(.5)
else:
    raise AssertionError("Desktop control socket never started")
settings = load_settings(paths)
assert settings.port_base == expected
base = f"http://127.0.0.1:{expected}"
action = f"http://127.0.0.1:{expected + 2}"
with httpx.Client(timeout=5, follow_redirects=False) as client:
    assert client.get(base + "/static/style.css").status_code == 200
    assert client.get(base + "/assets/mailroom.svg").status_code == 200
    assert "Open Mailroom from your app menu" in client.get(base).text
    assert client.get(settings.mcp_url).status_code == 401
    assert client.get(action, headers={"Host": "untrusted.example"}).status_code == 400
    assert client.get(action).status_code == 401
    url = control.ask(sock, "login-link")
    assert urlsplit(url).port == expected
    if expected != 8736:
        # A token from this profile must not authenticate the other profile.
        wrong_url = url.replace(f":{expected}/", ":8736/", 1)
        assert client.get(wrong_url).status_code == 401
        own_key = keystore.local_token(paths, "interactive")
        assert client.get("http://127.0.0.1:8737/mcp", headers={"Authorization": f"Bearer {own_key}"}).status_code == 401
    welcome = client.get(url, follow_redirects=True)
    assert welcome.status_code == 200 and "Welcome to Mailroom" in welcome.text
    assert "Connect your AI" in client.get(base + "/settings").text
    phone_key = keystore.local_token(paths, "action")
    assert client.get(action, params={"key": phone_key}).status_code == 200
config = Path.home() / ".codex" / "config.toml"
config.parent.mkdir(exist_ok=True)
# Simulate a connection saved by the previous release.
token = keystore.local_token(paths, "interactive")
config.write_text('[mcp_servers.mailroom]\nurl = "http://127.0.0.1:8737/mcp"\n'
                  f'http_headers = {{ Authorization = "Bearer {token}" }}\n')
r = subprocess.run(["mailroom", "install-clients", "--apply"], capture_output=True, text=True, check=True)
saved = tomllib.loads(config.read_text())["mcp_servers"]["mailroom"]
assert saved["url"] == settings.mcp_url and saved["http_headers"]["Authorization"] == f"Bearer {token}"
assert token not in r.stdout
r = subprocess.run(["mailroom-app", "open"], capture_output=True, text=True)
assert "/login/" not in r.stdout + r.stderr
print(f"Profile on {expected} passed")
PYTHON
for profile in tester tester2; do
  useradd -m "$profile"
  install -d -m 700 -o "$profile" "/tmp/runtime-$profile"
done
run_profile() {
  local profile=$1
  shift
  su "$profile" -s /bin/bash -c "export XDG_RUNTIME_DIR=/tmp/runtime-$profile; $*"
}
run_profile tester 'mailroom-app --background' >/tmp/tester-app.log 2>&1 &
first_pid=$!
run_profile tester 'python3 -I /tmp/check-mailroom.py 8736'
run_profile tester2 'mailroom-app --background' >/tmp/tester2-app.log 2>&1 &
second_pid=$!
run_profile tester2 'python3 -I /tmp/check-mailroom.py 8739'
run_profile tester 'python3 -I /tmp/check-mailroom.py 8736'
run_profile tester2 'mailroom-app quit'
wait "$second_pid"
for i in $(seq 1 40); do
  if ! curl -s -o /dev/null http://127.0.0.1:8739/; then break; fi
  sleep .25
done
run_profile tester2 'mailroom-app --background' >/tmp/tester2-restart.log 2>&1 &
second_pid=$!
run_profile tester2 'python3 -I /tmp/check-mailroom.py 8739'
run_profile tester 'mailroom-app quit'
run_profile tester2 'mailroom-app quit'
wait "$first_pid"
wait "$second_pid"
for i in $(seq 1 40); do
  if ! curl -s -o /dev/null http://127.0.0.1:8736/ && ! curl -s -o /dev/null http://127.0.0.1:8739/; then break; fi
  sleep .25
done
if curl -s -o /dev/null http://127.0.0.1:8736/ || curl -s -o /dev/null http://127.0.0.1:8739/; then
  echo "FAIL: app still running after quit"; exit 1
fi
echo PASS
CONTAINER
