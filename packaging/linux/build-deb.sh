#!/usr/bin/env bash
# Build dist/mailroom_<version>_amd64.deb. Dependencies are installed for Ubuntu 24.04's Python 3.12 inside a container.
set -euo pipefail
cd "$(dirname "$0")/../.."
version=$(python3 -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
rm -rf build/deb dist/mailroom-*.whl
uv build --wheel -q -o dist
wheel=$(ls dist/mailroom-"$version"-*.whl)
root=build/deb/root
mkdir -p "$root/opt/mailroom/lib" "$root/usr/bin" "$root/usr/share/applications" "$root/etc/xdg/autostart" \
         "$root/usr/share/icons/hicolor/scalable/apps" "$root/DEBIAN"
docker run --rm -v "$PWD:/src" -w /src ubuntu:24.04 bash -euo pipefail -c "
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null && apt-get install -y -qq python3-pip >/dev/null
  pip install -q --no-compile --break-system-packages --target $root/opt/mailroom/lib $wheel
  rm -rf $root/opt/mailroom/lib/bin
  chown -R $(id -u):$(id -g) build"
sed "s/@MODULE@/mailroom.app/" packaging/linux/launcher.sh > "$root/usr/bin/mailroom-app"
sed "s/@MODULE@/mailroom.cli/" packaging/linux/launcher.sh > "$root/usr/bin/mailroom"
chmod 755 "$root/usr/bin/mailroom-app" "$root/usr/bin/mailroom"
install -m 644 packaging/linux/mailroom.desktop "$root/usr/share/applications/mailroom.desktop"
install -m 644 packaging/linux/mailroom-autostart.desktop "$root/etc/xdg/autostart/mailroom.desktop"
install -m 644 src/mailroom/assets/mailroom.svg "$root/usr/share/icons/hicolor/scalable/apps/mailroom.svg"
install -D -m 644 LICENSE "$root/usr/share/doc/mailroom/copyright"
size=$(du -sk "$root" | cut -f1)
sed -e "s/@VERSION@/$version/" -e "s/@SIZE@/$size/" packaging/linux/control.in > "$root/DEBIAN/control"
find "$root" -type d -exec chmod 755 {} +
out="dist/mailroom_${version}_amd64.deb"
dpkg-deb --root-owner-group --build "$root" "$out" >/dev/null
echo "$out"
