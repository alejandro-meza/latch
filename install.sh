#!/usr/bin/env bash
# Build the static Rust package from this checkout and install it for this user.
set -euo pipefail

die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
./install.sh [--prefix DIR]    Build and install latch (default ~/.local)

The build needs Cargo. Running latch does not.
HELP
}

if [[ ${1:-} == --help || ${1:-} == -h ]]; then usage; exit 0; fi
prefix=${HOME:?}/.local
if (($#)); then
    [[ $# == 2 && $1 == --prefix && -n $2 ]] || die "Expected --prefix DIR"
    prefix=$2
    [[ $prefix == /* ]] || prefix=$PWD/$prefix
fi
cd -- "$(dirname -- "$0")"
command -v cargo >/dev/null || die "Cargo is required to build Latch"

archive=$(./scripts/package-rust.sh static | sed -n 's/^Built //p')
[[ -f $archive ]] || die "The build did not produce a package"
tmp=$(mktemp -d rust/dist/.install.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
tar -xzf "$archive" -C "$tmp"
"$tmp/$(basename -- "$archive" .tar.gz)/install.sh" --prefix "$prefix"

bin=$(cd -- "$prefix/bin" && pwd -P)
found=$(command -v latch) || found=
if [[ -L $bin/latch && $(readlink -- "$bin/latch") == ../lib/latch-rs/current/latch-rs &&
      $found != "$prefix/bin/latch" && $found != "$bin/latch" ]]; then
    printf 'install.sh: latch does not resolve to %s. Put that directory first in PATH.\n' "$bin/latch" >&2
fi
