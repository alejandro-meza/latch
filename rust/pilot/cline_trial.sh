#!/usr/bin/env bash
# Linux launcher for adoption.py --live-jsonl. Cline prompt mode may run
# commands without a TTY. Keep the workspace disposable and the profile read-only.
set -euo pipefail
project=$(pwd -P)
root=${project%/project}
[[ $project == /tmp/la-*/project && -f $root/adapter && -f .latch-agents/cline &&
   -f $root/events && -f challenge && -O $root ]] || {
    echo "Use this launcher inside a temporary Cline trial." >&2
    exit 2
}
exe=$(command -v cline)
pnpm=$HOME/.local/share/pnpm
mounts=()
case $exe in
    "$pnpm"/bin/*) mounts+=(--ro-bind "$pnpm" "$pnpm") ;;
    /usr/*|/bin/*) ;;
    *) mounts+=(--ro-bind "$(realpath "$exe")" "$exe") ;;
esac
for item in passwd group nsswitch.conf hosts resolv.conf ssl/certs localtime os-release ld.so.cache gai.conf services; do
    mounts+=(--ro-bind-try "$(realpath -m "/etc/$item")" "/etc/$item")
done
# Cline handles provider selection and authentication itself.
for item in settings/providers.json settings/global-settings.json secrets.json; do
    path=$HOME/.cline/data/$item
    mounts+=(--ro-bind-try "$path" "$path")
done
exec bwrap --unshare-all --share-net --die-with-parent --new-session \
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
    --symlink usr/lib64 /lib64 --proc /proc --dev /dev --tmpfs /tmp \
    --tmpfs /home --dir "$HOME" --dir /run --dir /var --symlink /tmp /var/tmp \
    --bind "$root" "$root" "${mounts[@]}" --chdir "$project" \
    --setenv PATH "$(dirname "$exe"):/usr/bin:/bin" --setenv TMPDIR /tmp \
    --setenv CI 1 -- "$exe" "$@"
