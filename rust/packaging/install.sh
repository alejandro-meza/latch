#!/usr/bin/env bash
# Also installed as latch-rs-ctl. Only the child of "exec" sees a latch alias.
set -euo pipefail

die() { printf 'latch-rs: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
./install.sh [--prefix /absolute/path]     Install latch, latch-rs and latch-rs-ctl (default ~/.local)
./install.sh --verify                     Check the extracted package
latch-rs-ctl status                       Show both releases and who owns the latch command
latch-rs-ctl exec NAME -- COMMAND [ARG...] Run with latch mapped to Rust in this process
latch-rs-ctl prepare HARNESS PROJECT       Add a local shell adapter and skill
latch-rs-ctl rollback                     Switch back to the previous Rust build
latch-rs-ctl uninstall                    Remove verified, inactive releases and launchers
HELP
}
members=(LICENSE README.md SKILL.md TARGET THIRD_PARTY_NOTICES.txt VERSION install.sh latch-rs)
plain_dir() { [[ -d $1 && ! -L $1 ]] || die "Expected a directory at $1"; }
exists() { [[ -e $1 || -L $1 ]]; }

verify() (
    plain_dir "$1"
    cd -- "$1"
    for f in "${members[@]}" SHA256SUMS; do
        [[ -f $f && ! -L $f ]] || die "Missing or invalid $f"
    done
    # Generate the expected list ourselves. Reject omitted, extra or redirected entries.
    sha256sum -- "${members[@]}" | cmp -s - SHA256SUMS || die "Package checksum mismatch in $PWD"
    [[ $(<VERSION) =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9.-]+)?$ ]] || die "Invalid version"
    [[ $(<TARGET) =~ ^x86_64-unknown-linux-gnu-(dynamic|static)$ ]] || die "Invalid target"
    [[ -x latch-rs && -x install.sh ]] || die "Package executables are missing execute permission"
)
identity() {
    local digest
    digest=$(cd -- "$1" && sha256sum SHA256SUMS)
    printf 'releases/v%s-%s' "$(<"$1/VERSION")" "${digest:0:16}"
}

# Check links and the manifest identity before managing any existing release.
check_release() {
    local rel=$1
    [[ $rel =~ ^releases/v[0-9][a-zA-Z0-9.-]*-[a-f0-9]{16}$ ]] || die "Invalid release path: $rel"
    verify "$root/$rel"
    [[ $(identity "$root/$rel") == "$rel" ]] || die "Release identity changed: $rel"
    plain_dir "$root/$rel/compat"
    [[ $(readlink -- "$root/$rel/compat/latch") == ../latch-rs ]] || die "Unexpected compatibility link"
}

read_slot() {
    local link=$root/$1
    if exists "$link"; then
        [[ -L $link ]] || die "Refusing to replace $link"
        readlink -- "$link"
    fi
}

check_launcher() {
    if exists "$bin/$1"; then
        [[ -L $bin/$1 && $(readlink -- "$bin/$1") == "../lib/latch-rs/current/$2" ]] ||
            die "Unmanaged launcher at $bin/$1"
    elif [[ $action != install ]]; then
        die "Missing launcher $bin/$1"
    fi
}

# "latch" is optional. Another tool may own the name, so report it and never fail.
latch_state() {
    if ! exists "$bin/latch"; then
        echo missing
    elif [[ -L $bin/latch && $(readlink -- "$bin/latch") == ../lib/latch-rs/current/latch-rs ]]; then
        echo managed
    else
        echo unmanaged
    fi
}

stage=
committed=false
added_release=
changed_links=()
removed_paths=()

start_transaction() {
    stage=$(mktemp -d "$root/.txn.XXXXXXXX")
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
}

restore_install() {
    local i path old new actual failed=false
    for ((i=${#changed_links[@]} - 3; i >= 0; i-=3)); do
        path=${changed_links[i]}
        old=${changed_links[i + 1]}
        new=${changed_links[i + 2]}
        actual=$(readlink -- "$path") || actual=
        if [[ -e $path && ! -L $path ]] ||
           [[ -n $actual && $actual != "$old" && $actual != "$new" ]]; then
            failed=true
            continue
        fi
        if [[ $actual == "$old" ]]; then continue; fi
        if [[ -z $old ]]; then
            unlink -- "$path" || failed=true
        else
            if ! { ln -s -- "$old" "$stage/recover.$i" &&
                   mv -Tf -- "$stage/recover.$i" "$path"; }; then
                failed=true
            fi
        fi
    done
    # Leave the verified release available if any link could not be restored.
    if "$failed"; then return 1; fi
    if [[ -n $added_release && ! -d $stage/new ]]; then
        mv -T -- "$added_release" "$stage/new" || return 1
    fi
}

restore_uninstall() {
    local i backup failed=false
    for ((i=${#removed_paths[@]} - 1; i >= 0; i--)); do
        backup=$stage/removed.$i
        if exists "$backup"; then
            mv -nT -- "$backup" "${removed_paths[i]}" || failed=true
            if exists "$backup"; then failed=true; fi
        fi
    done
    ! "$failed"
}

cleanup() {
    if [[ -z $stage ]]; then return; fi
    trap '' HUP INT TERM
    if ! "$committed"; then
        if ! restore_install || ! restore_uninstall; then
            printf 'latch-rs: Could not restore all files. Recovery files are in %s\n' "$stage" >&2
            return 1
        fi
    fi
    rm -rf -- "$stage"
    stage=
}

replace_slot() {
    local slot=$1 new=$2 old=$3
    ln -s -- "$new" "$stage/$slot"
    changed_links+=("$root/$slot" "$old" "$new")
    mv -Tf -- "$stage/$slot" "$root/$slot"
}

switch_to() {
    local rel=$1
    if [[ $rel == "$current" ]]; then return; fi
    if [[ -n $current ]]; then
        replace_slot previous "$current" "$previous"
    fi
    replace_slot current "$rel" "$current"
}

ensure_launcher() {
    local path=$bin/$1 target=../lib/latch-rs/current/$2
    if ! exists "$path"; then
        changed_links+=("$path" "" "$target")
        ln -sT -- "$target" "$path"
    fi
}

install_release() {
    local dest=$root/$release command=latch
    if exists "$dest"; then
        check_release "$release"
    else
        mkdir -p -- "$stage/new/compat"
        for f in "${members[@]}" SHA256SUMS; do cp -- "$package/$f" "$stage/new/$f"; done
        chmod 755 "$stage/new/"{install.sh,latch-rs}
        ln -s ../latch-rs "$stage/new/compat/latch"
        verify "$stage/new"
        [[ $(identity "$stage/new") == "$release" ]] || die "Package changed during installation"
        added_release=$dest
        mv -T -- "$stage/new" "$dest"
    fi
    ensure_launcher latch-rs latch-rs
    ensure_launcher latch-rs-ctl install.sh
    # Keep an unmanaged latch. The other two launchers still work beside it.
    ensure_launcher latch latch-rs
    switch_to "$release"
    committed=true
    if [[ $(latch_state) != managed ]]; then
        command=latch-rs
        printf 'latch-rs: Did not install latch. Kept the unmanaged %s\n' "$bin/latch" >&2
    fi
    printf 'Installed %s\nRun %q --json doctor\n' "$release" "$bin/$command"
}

retire_path() {
    local path=$1 backup=$stage/removed.${#removed_paths[@]}
    removed_paths+=("$path")
    mv -T -- "$path" "$backup"
}

retire_empty_dir() {
    [[ -r $1 && -x $1 ]] || die "Cannot inspect directory $1"
    local -a contents=("$1/"*)
    if ((${#contents[@]} > 0)); then return; fi
    local backup=$stage/removed.${#removed_paths[@]}
    retire_path "$1"
    contents=("$backup/"*)
    ((${#contents[@]} == 0)) || die "Files appeared while removing $1"
}

uninstall_releases() {
    local dir fd f
    local -a releases
    shopt -s dotglob nullglob
    releases=("$root/releases/"*)
    # Hold all locks until the end. If any release is in use, leave every release intact.
    for dir in "${releases[@]}"; do
        check_release "releases/${dir##*/}"
        exec {fd}<"$dir/latch-rs"
        flock -xn "$fd" || die "A daemon, MCP server or scoped command still uses $dir. Finish its work before uninstalling."
    done
    start_transaction
    if [[ $(latch_state) == managed ]]; then retire_path "$bin/latch"; fi
    retire_path "$bin/latch-rs-ctl"
    retire_path "$bin/latch-rs"
    retire_path "$root/current"
    if [[ -n $previous ]]; then retire_path "$root/previous"; fi
    for dir in "${releases[@]}"; do
        for f in "${members[@]}" SHA256SUMS compat/latch; do retire_path "$dir/$f"; done
        retire_empty_dir "$dir/compat"
        retire_empty_dir "$dir"
    done
    retire_empty_dir "$root/releases"
    committed=true
    cleanup
    rmdir --ignore-fail-on-non-empty -- "$root" 2>/dev/null || :
    printf 'Removed Rust launchers and releases. Project adapters and session data were left in place.\n'
}

# Match bytes in a function of its own: the locale also changes how %q writes
# the adapter, which must stay equal to the one that an earlier release wrote.
has_controls() {
    local LC_ALL=C
    [[ $1 == *[[:cntrl:]]* || $1 == *$'\xc2'[$'\x80'-$'\x9f']* ]]
}

prepare_project() {
    local name=$1 project native skill wrapper tag path
    case $name in
        claude|cline|kimi|opencode|lumo) native=.$name ;;
        codex|kilo|goose|pi|agy) native=.agents ;;
        *) die "Unknown harness: $name" ;;
    esac
    # Keep trailing newlines in the resolved path so the check sees them.
    project=$(CDPATH= cd -- "$2" >/dev/null && pwd -P && printf '.') 2>/dev/null ||
        die "Select an existing project"
    project=${project%$'\n.'}
    if has_controls "$project"; then
        die "Project path contains control characters: $(printf '%q' "$project")"
    fi
    skill=$native/skills/latch-agent/SKILL.md
    wrapper=.latch-agents/$name
    tag=$(printf '%s' "$project" | sha256sum)
    # Make shell-quoted, absolute invocations independent of PATH and the checkout.
    printf '#!/bin/bash\nexec %q --json --agent %s-%s "$@"\n' "$bin/latch-rs" "$name" "${tag:0:12}" > "$stage/adapter"
    printf 'Use the %s adapter `./%s` from this project root. Read `%s` for commands. Start with `./%s doctor`.\n' \
        "$name" "$wrapper" "$skill" "$wrapper" > "$stage/hint"
    local -a paths=("$wrapper" "$wrapper.md" "$skill")
    local -a files=("$stage/adapter" "$stage/hint" "$root/$current/SKILL.md")
    for path in .latch-agents "$native" "$native/skills" "$native/skills/latch-agent"; do
        if exists "$project/$path"; then plain_dir "$project/$path"; fi
    done
    for i in 0 1 2; do
        path=$project/${paths[i]}
        if exists "$path"; then
            [[ ! -L $path && -f $path ]] && cmp -s -- "$path" "${files[i]}" || die "Existing project file differs: $path"
        fi
    done
    mkdir -p -- "$project/.latch-agents" "$project/${skill%/*}"
    for i in 0 1 2; do
        path=$project/${paths[i]}
        if ! exists "$path"; then
            (set -C; cat -- "${files[i]}" > "$path")
            if [[ $i == 0 ]]; then chmod 700 "$path"; fi
        fi
    done
    [[ -x $project/$wrapper ]] || die "Adapter is not executable"
    printf 'Prepared %s/%s\n' "$project" "$wrapper"
}

if [[ ${1:-} == --help || ${1:-} == -h ]]; then usage; exit 0; fi
if [[ ${0##*/} == latch-rs-ctl ]]; then
    prefix=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
    action=${1:-status}
    if (($#)); then shift; fi
    case $action in
        status|rollback|uninstall) (($# == 0)) || die "Unexpected argument" ;;
        exec) (($# >= 3)) && [[ $1 =~ ^[a-zA-Z0-9_-]{1,32}$ && $2 == -- ]] || die "Expected exec NAME -- COMMAND" ;;
        prepare) (($# == 2)) || die "Expected prepare HARNESS PROJECT" ;;
        *) die "Unknown action. See latch-rs-ctl --help" ;;
    esac
else
    action=install
    package=$(cd -- "$(dirname -- "$0")" && pwd -P)
    verify "$package"
    if [[ ${1:-} == --verify ]]; then echo 'Package verified'; exit 0; fi
    prefix=${HOME:?}/.local
    if (($#)); then
        [[ $# == 2 && $1 == --prefix ]] || die "Expected --prefix /absolute/path"
        prefix=$2
    fi
    [[ $prefix == /* && $prefix != *:* && $prefix != *$'\n'* ]] || die "Expected an absolute prefix usable in PATH"
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || die "This package requires Linux x86-64"
    [[ $("$package/latch-rs" version) == "latch v$(<"$package/VERSION")" ]] || die "Binary version or host mismatch"
    release=$(identity "$package")
    mkdir -p -- "$prefix"
    prefix=$(cd -- "$prefix" && pwd -P)
fi

bin=$prefix/bin
root=$prefix/lib/latch-rs
exec 9<"$prefix"
flock -x -w 30 -E 75 9 || {
    if (($? == 75)); then die "Another process holds the lock on $prefix"; fi
    die "Could not lock $prefix"
}
for path in "$bin" "$prefix/lib" "$root" "$root/releases"; do
    if [[ $action == install ]] && ! exists "$path"; then
        if [[ $path == "$root" ]]; then
            mkdir -m 700 -- "$path"
        else
            mkdir -- "$path"
        fi
    fi
    plain_dir "$path"
done
check_launcher latch-rs latch-rs
check_launcher latch-rs-ctl install.sh
current=$(read_slot current)
previous=$(read_slot previous)
if [[ -n $current ]]; then check_release "$current"; elif [[ $action != install ]]; then die "No active release"; fi
if [[ -n $previous ]]; then check_release "$previous"; fi
# Only after the checks: a rejected upgrade leaves the directory as it was.
if [[ $action == install && -O $root ]]; then chmod 00700 -- "$root"; fi

case $action in
    status)
        printf 'Current: %s\nPrevious: %s\nLatch command: %s\n' "$current" "${previous:-none}" "$(latch_state)"
        ;;
    exec)
        export LATCH_AGENT=$1
        unset LATCH_RS_SOCKET
        export PATH="$root/$current/compat:$bin:$PATH"
        shift 2
        # Pin the selected release before letting other managers use the prefix.
        executable=$root/$current/latch-rs
        exec {release_fd}<"$executable"
        flock -s "$release_fd"
        exec 9<&-
        # The flock supervisor keeps the pin. Close both descriptors in its child
        # so that a daemon or a detached command cannot inherit the scoped lock.
        exec flock --shared --close -- "$executable" bash -c '
            release_fd=$1
            shift
            exec {release_fd}<&-
            exec "$@"
        ' bash "$release_fd" "$@"
        ;;
    uninstall) uninstall_releases ;;
    *)
        start_transaction
        case $action in
            prepare) prepare_project "$@" ;;
            install) install_release ;;
            rollback)
                [[ -n $previous && $previous != "$current" ]] || die "No previous release"
                switch_to "$previous"
                committed=true
                printf 'Restored %s\n' "$previous"
                ;;
        esac
        ;;
esac
