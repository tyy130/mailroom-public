#!/usr/bin/env bash
# Install the .deb in a clean Ubuntu 24.04 container and check the app really starts and serves its UI.
set -euo pipefail
cd "$(dirname "$0")/../.."
deb=$(ls -t dist/mailroom_*_amd64.deb 2>/dev/null | head -1 || true)
[ -n "$deb" ] || { echo "FAIL: no .deb in dist/ (run packaging/linux/build-deb.sh)"; exit 1; }
docker run --rm -v "$PWD/dist:/dist:ro" ubuntu:24.04 bash -euo pipefail -c "
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null
  apt-get install -y -qq /dist/$(basename "$deb") curl >/dev/null
  # Desktop systems often carry old copies of optional libraries; they must not break the app.
  apt-get install -y -qq python3-httptools python3-brotli >/dev/null
  # Mint 22 ships a websockets build without the sans-I/O API; plant one like it.
  mkdir -p /usr/lib/python3/dist-packages/websockets && touch /usr/lib/python3/dist-packages/websockets/__init__.py \
    /usr/lib/python3/dist-packages/websockets/server.py
  mailroom --help >/dev/null
  test -f /usr/share/applications/mailroom.desktop
  test -f /etc/xdg/autostart/mailroom.desktop
  test -f /usr/share/icons/hicolor/scalable/apps/mailroom.svg
  useradd -m tester
  su tester -s /bin/bash -c 'set -euo pipefail
    export XDG_RUNTIME_DIR=/tmp/rt; mkdir -p -m 700 \$XDG_RUNTIME_DIR
    mailroom-app --background >/tmp/app.log 2>&1 &
    for i in \$(seq 1 40); do curl -s -o /dev/null http://127.0.0.1:8736/static/style.css && break; sleep 0.5; done
    test \"\$(curl -s -o /dev/null -w %{http_code} http://127.0.0.1:8736/static/style.css)\" = 200
    curl -s http://127.0.0.1:8736/ | grep -q \"Open Mailroom from your app menu\"
    test \"\$(curl -s -o /dev/null -w %{http_code} http://127.0.0.1:8737/mcp)\" = 401
    test \"\$(curl -s -o /dev/null -w %{http_code} -H \"Host: untrusted.example\" http://127.0.0.1:8738/)\" = 400
    login_url=\$(python3 -I -c \"import sys; sys.path.insert(0, \\\"/opt/mailroom/lib\\\"); from mailroom import control; print(control.ask(control.socket_path(), \\\"login-link\\\"))\")
    curl -fsSL -c /tmp/mailroom-cookies \"\$login_url\" | grep -q \"Welcome to Mailroom\"
    curl -fsS -b /tmp/mailroom-cookies http://127.0.0.1:8736/settings | grep -q \"Connect your AI\"
    mkdir -p \$HOME/.codex
    touch \$HOME/.codex/config.toml
    mailroom install-clients --apply >/tmp/connect.log
    grep -q \"Codex: added\" /tmp/connect.log
    grep -q \"mcp_servers.mailroom\" \$HOME/.codex/config.toml
    mailroom-app open >/tmp/open.log 2>&1 || true
    if grep -q /login/ /tmp/open.log; then echo \"login link leaked to stdout\"; exit 1; fi
    mailroom-app quit
    for i in \$(seq 1 20); do curl -s -o /dev/null http://127.0.0.1:8736/ || break; sleep 0.5; done
    if curl -s -o /dev/null http://127.0.0.1:8736/; then echo \"app still running after quit\"; exit 1; fi
  '
  echo PASS
"
