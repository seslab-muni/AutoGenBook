#!/bin/sh
# Installs the one pandoc release the engine is tested against (Dockerfile and CI both run this),
# so citation rendering (pandoc's built-in citeproc and its CSL locales) is identical everywhere.
# Bumping the version: update all three values from https://github.com/jgm/pandoc/releases and
# re-run the citeproc golden tests (`pytest tests/engine -k citeproc`).
set -eu

PANDOC_VERSION=3.15
SHA256_AMD64=8cb01c687bb34322bbd52e8f159ef91132cba729030f047ffcb4a9cc8b2f35e4
SHA256_ARM64=78dd618967876d37e7afea776b0bf074a866751b28be55c44216c3fbae6f1794

arch="$(dpkg --print-architecture)"
case "$arch" in
    amd64) sha256="$SHA256_AMD64" ;;
    arm64) sha256="$SHA256_ARM64" ;;
    *) echo "install-pandoc: no pinned pandoc build for $arch" >&2; exit 1 ;;
esac

deb="$(mktemp -d)/pandoc.deb"
python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
    "https://github.com/jgm/pandoc/releases/download/${PANDOC_VERSION}/pandoc-${PANDOC_VERSION}-1-${arch}.deb" "$deb"
echo "${sha256}  ${deb}" | sha256sum -c -
${SUDO:-} dpkg -i "$deb"
rm -f "$deb"
pandoc --version | head -n 1
