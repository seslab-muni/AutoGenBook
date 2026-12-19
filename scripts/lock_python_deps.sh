#!/usr/bin/env sh
# Regenerates every Python lockfile from the hand-edited manifests:
#
#   requirements.txt + api/requirements.txt -> api/requirements.lock        (Docker image)
#   api/requirements-dev.txt                -> api/requirements-dev.lock    (CI, local test env)
#   api/requirements-build.txt              -> api/requirements-build.lock  (build backends)
#   pyproject.toml                          -> uv.lock                      (engine package + extras)
#
# Run it after editing any of those manifests. Existing pins are kept unless an argument asks
# otherwise, e.g. `--upgrade` (everything) or `--upgrade-package pillow` (one package). The
# `exclude-newer` cooldown in pyproject.toml's [tool.uv] applies to all of them.
#
# `--check` changes nothing and fails when a lockfile's pins no longer match its manifests. It
# compares `name==version` lines only: a wheel uploaded later to a pinned version changes the
# hash list, not the pin, and is no reason to fail.
set -eu
cd "$(dirname "$0")/.."

compile() {
    uv pip compile --universal --python-version 3.12 --generate-hashes \
        --custom-compile-command "scripts/lock_python_deps.sh" "$@"
}

lock_all() {
    out=$1
    shift
    compile requirements.txt api/requirements.txt -o "$out/requirements.lock" "$@"
    compile requirements.txt api/requirements-dev.txt --constraint "$out/requirements.lock" \
        -o "$out/requirements-dev.lock" "$@"
    compile api/requirements-build.txt -o "$out/requirements-build.lock" "$@"
}

pins() {
    grep -E '^[A-Za-z0-9]' "$1" | sed 's/ .*//'
}

if [ "${1:-}" = "--check" ]; then
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    for name in requirements.lock requirements-dev.lock requirements-build.lock; do
        cp "api/$name" "$work/$name"
    done
    lock_all "$work" --quiet
    status=0
    for name in requirements.lock requirements-dev.lock requirements-build.lock; do
        pins "api/$name" > "$work/$name.committed"
        pins "$work/$name" > "$work/$name.resolved"
        if ! diff -u "$work/$name.committed" "$work/$name.resolved"; then
            echo "api/$name is out of date: run scripts/lock_python_deps.sh" >&2
            status=1
        fi
    done
    uv lock --check || status=1
    exit $status
fi

lock_all api "$@"
uv lock "$@"
