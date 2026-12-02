#!/usr/bin/env bash
# Build a .deb package of BitTwin with nothing but dpkg-deb (part of every
# Ubuntu install). It installs to /usr and depends only on Ubuntu packages.
#
#   tools/build-deb.sh            -> dist/bittwin_<version>_all.deb
#   tools/build-deb.sh OUTDIR     -> OUTDIR/bittwin_<version>_all.deb
#
# Install with:  sudo apt install ./dist/bittwin_<version>_all.deb
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
OUT="${1:-dist}"
VERSION="$(python3 -c 'import bittwin; print(bittwin.__version__)')"
NAME="bittwin_${VERSION}_all"
MAINT_NAME="$(git -c safe.directory="$PWD" config user.name 2>/dev/null || echo narl3yyy-svg)"
MAINT_MAIL="$(git -c safe.directory="$PWD" config user.email 2>/dev/null || echo noreply@github.com)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/$NAME"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/bittwin" \
         "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/scalable/apps" \
         "$PKG/usr/share/doc/bittwin"

# Program files: only what git tracks, no caches. safe.directory: the
# checkout may belong to another user (e.g. CI containers running as root);
# git is only asked for the file list here.
git -c safe.directory="$PWD" ls-files -z bittwin assets | while IFS= read -r -d '' f; do
    mkdir -p "$PKG/usr/share/bittwin/$(dirname "$f")"
    cp "$f" "$PKG/usr/share/bittwin/$f"
done

cat > "$PKG/usr/bin/bittwin" <<'LAUNCH'
#!/bin/sh
# BitTwin launcher (window, or command line with a subcommand).
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/usr/share/bittwin exec python3 -m bittwin "$@"
LAUNCH

sed "s|@EXEC@|/usr/bin/bittwin|" assets/bittwin.desktop > "$PKG/usr/share/applications/bittwin.desktop"
cp assets/bittwin.svg "$PKG/usr/share/icons/hicolor/scalable/apps/bittwin.svg"
cp README.md SECURITY.md "$PKG/usr/share/doc/bittwin/"
{
    echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
    echo "Upstream-Name: BitTwin"
    echo "Source: https://github.com/narl3yyy-svg/BitTwin"
    echo
    echo "Files: *"
    echo "Copyright: narl3yyy-svg"
    echo "License: GPL-3.0"
    echo " On Ubuntu, the full text is in /usr/share/common-licenses/GPL-3."
} > "$PKG/usr/share/doc/bittwin/copyright"

SIZE_KB="$(du -sk "$PKG/usr" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<CONTROL
Package: bittwin
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Maintainer: ${MAINT_NAME} <${MAINT_MAIL}>
Installed-Size: ${SIZE_KB}
Depends: python3 (>= 3.12), python3-pyqt6, python3-paramiko, qt6-svg-plugins | libqt6svg6
Recommends: python3-keyring, openssh-client
Homepage: https://github.com/narl3yyy-svg/BitTwin
Description: verified, bit-for-bit folder synchronisation
 BitTwin mirrors, updates or two-way syncs folders between local drives
 and SFTP servers. Every copy is written to a temporary file, flushed to
 disk, read back and checked with SHA-256 before it replaces anything.
 Fully manual: no background service, no scheduler, no telemetry.
CONTROL

# Standard permissions regardless of the builder's umask.
find "$PKG" -type d -exec chmod 755 {} +
find "$PKG" -type f -exec chmod 644 {} +
chmod 755 "$PKG/usr/bin/bittwin"

mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$OUT/${NAME}.deb" >/dev/null
echo "Built $OUT/${NAME}.deb"
