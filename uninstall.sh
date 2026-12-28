#!/usr/bin/env bash
# Remove the Rust installation. Session data stays in place.
set -euo pipefail

die() { printf 'uninstall.sh: %s\n' "$*" >&2; exit 1; }

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    echo './uninstall.sh [--prefix DIR]    Remove the Rust installation (default ~/.local)'
    exit 0
fi
prefix=${HOME:?}/.local
if (($#)); then
    [[ $# == 2 && $1 == --prefix && -n $2 ]] || die "Expected --prefix DIR"
    prefix=$2
    [[ $prefix == /* ]] || prefix=$PWD/$prefix
fi
ctl=$prefix/bin/latch-rs-ctl
[[ -x $ctl ]] || die "No Rust installation under $prefix"
exec "$ctl" uninstall
