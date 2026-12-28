#!/usr/bin/env bash
# Exercise extracted Linux binaries in local, disposable userspaces.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
if (($# < 2)); then
    echo "Usage: $0 PACKAGE.tar.gz LOCAL_IMAGE [LOCAL_IMAGE ...]" >&2
    exit 2
fi
archive=$1
shift
name=$(basename -- "$archive" .tar.gz)
(cd -- "$(dirname -- "$archive")" && sha256sum --check --strict "$name.tar.gz.sha256")
tmp=$(mktemp -d /tmp/latch-linux-XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
tar -xzf "$archive" -C "$tmp" "$name/latch-rs"
for image in "$@"; do
    printf '\nTesting %s on %s\n' "$name" "$image"
    docker run --rm --init --pull=never --network=none --read-only --user 10001:10001 \
        --cap-drop=ALL --security-opt=no-new-privileges --tmpfs /tmp:mode=1777 \
        --mount "type=bind,source=$tmp/$name/latch-rs,target=/latch-rs,readonly" \
        --entrypoint /bin/sh -i "$image" -eu <<'SMOKE'
grep -E "^(PRETTY_NAME|VERSION_ID)=" /etc/os-release
export HOME=/tmp/home TMPDIR=/tmp TMUX_TMPDIR=/tmp LATCH_AGENT=smoke
mkdir -m 700 "$HOME"
cd "$HOME"
cli() { /latch-rs --json "$@"; }
trap 'cli stop >/dev/null' EXIT
cli version
cli doctor | grep -F '"running":false'
start=$(cli run cat) || { printf "%s\n" "$start" >&2; exit 1; }
id=$(printf '%s\n' "$start" | sed -n 's/.*"session_id":"\([0-9a-f]\{8\}\)".*/\1/p')
test -n "$id"
cli doctor | grep -F '"running":true' | grep -F '"daemon":"rust"'
cli sessions | grep -F "\"id\":\"$id\""
cli send "$id" linux-ready --enter
cli expect "$id" linux-ready --timeout 3 | grep -F '"found":true' | grep -F linux-ready
cli output "$id" | grep -F '"output":""'
cli kill "$id"
cli sessions | grep -F '"sessions":[]'
cli stop
trap - EXIT
test ! -e "$HOME/.latch-rs/smoke/.latch/latch.sock"
SMOKE
done
