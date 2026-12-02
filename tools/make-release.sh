#!/usr/bin/env bash
# Build a signed release on your own machine.
#
#   tools/make-release.sh              -> dist/BitTwin-<version>.tar.gz
#                                         dist/bittwin_<version>_all.deb
#                                         dist/SHA256SUMS
#                                         dist/SHA256SUMS.minisig  (or .asc with GPG)
#   tools/make-release.sh --unsigned   -> the same without a signature (not for publishing)
#
# Signing uses minisign if it is installed (key: ~/.minisign/minisign.key, or
# set MINISIGN_KEY), otherwise GPG (your default key, or set GPG_KEY to a key
# ID). The private key never leaves your machine; CI never signs anything.
#
# Upload all files to the GitHub release yourself. Users verify with:
#   minisign -Vm SHA256SUMS -p bittwin-release.pub   (or: gpg --verify SHA256SUMS.asc)
#   sha256sum -c SHA256SUMS
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
VERSION="$(python3 -c 'import bittwin; print(bittwin.__version__)')"
NAME="BitTwin-${VERSION}"
SIGN=1
case "${1:-}" in
    --unsigned) SIGN=0 ;;
    "") ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

if [ -n "$(git status --porcelain)" ]; then
    echo "Commit or stash your changes first - a release must match a commit exactly." >&2
    exit 1
fi

echo "Running the test suite..."
QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}" python3 -m unittest discover -s tests >/dev/null 2>&1 \
    || { echo "Tests failed - no release built." >&2; exit 1; }

rm -rf dist
mkdir -p dist
git archive --format=tar.gz --prefix="${NAME}/" -o "dist/${NAME}.tar.gz" HEAD
tools/build-deb.sh dist >/dev/null
( cd dist && sha256sum "${NAME}.tar.gz" "bittwin_${VERSION}_all.deb" > SHA256SUMS )

if [ "$SIGN" = 1 ]; then
    if [ -n "${MINISIGN_KEY:-}" ] && ! command -v minisign >/dev/null 2>&1; then
        echo "MINISIGN_KEY is set but minisign is not installed: sudo apt install minisign" >&2
        exit 1
    fi
    if [ -n "${MINISIGN_KEY:-}" ] && [ ! -f "$MINISIGN_KEY" ]; then
        echo "Signing key not found: $MINISIGN_KEY" >&2
        exit 1
    fi
    if command -v minisign >/dev/null 2>&1; then
        key="${MINISIGN_KEY:-$HOME/.minisign/minisign.key}"
        minisign -S -s "$key" -m dist/SHA256SUMS -t "BitTwin ${VERSION} ($(git rev-parse --short HEAD))"
        echo "Signed: dist/SHA256SUMS.minisig"
    elif command -v gpg >/dev/null 2>&1; then
        if [ -n "${GPG_KEY:-}" ]; then
            gpg --armor --detach-sign --local-user "$GPG_KEY" -o dist/SHA256SUMS.asc dist/SHA256SUMS
        else
            gpg --armor --detach-sign -o dist/SHA256SUMS.asc dist/SHA256SUMS
        fi
        echo "Signed: dist/SHA256SUMS.asc"
    else
        echo "Neither minisign nor gpg is installed - install one (sudo apt install minisign)," >&2
        echo "or build with --unsigned (such a release can't prove who made it)." >&2
        exit 1
    fi
else
    echo "WARNING: unsigned build - a checksum alone can't show who made these files." >&2
fi

echo "Built from commit $(git rev-parse --short HEAD):"
ls -l dist
cat dist/SHA256SUMS
