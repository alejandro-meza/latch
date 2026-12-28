#!/usr/bin/env bash
# Build local release artifacts only. No upload, installation or account setup.
set -euo pipefail
export LC_ALL=C
umask 022
cd -P -- "$(dirname -- "$0")/.."

die() { printf 'package-rust.sh: %s\n' "$*" >&2; exit 1; }
# Cargo and rustup also obey the files that they find in the parent directories.
# Below a shared directory such as /tmp, another user can place them.
ancestor=$PWD
while [[ -n $ancestor ]]; do
    ancestor=${ancestor%/*}
    for name in .cargo rust-toolchain rust-toolchain.toml; do
        path=$ancestor/$name
        [[ -e $path || -L $path ]] || continue
        owner=$(stat -c %u -- "$path")
        if [[ $owner != 0 && $owner != "$EUID" ]]; then
            die "Another user owns $path, which would change this build. Move the checkout elsewhere."
        fi
    done
done

target=x86_64-unknown-linux-gnu
[[ $(rustc -vV | awk '/^host:/{print $2}') == "$target" ]] || {
    echo "Build this release on $target" >&2
    exit 1
}
case ${1:-both} in
    dynamic|static) variants=("$1") ;;
    both) variants=(dynamic static) ;;
    *) echo "Usage: $0 [dynamic|static|both]" >&2; exit 1 ;;
esac
out=rust/dist
mkdir -p -- "$out"
tmp=$(mktemp -d "$out/.build.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
epoch=${SOURCE_DATE_EPOCH:-0}

for variant in "${variants[@]}"; do
    # Keep local account and checkout paths out of Rust panic diagnostics.
    flags=(
        "--remap-path-prefix=$PWD=/src/latch"
        "--remap-path-prefix=${CARGO_HOME:-$HOME/.cargo}=/cargo"
        "--remap-path-prefix=$(rustc --print sysroot)=/rust"
    )
    if [[ $variant == static ]]; then flags+=("-Ctarget-feature=+crt-static"); fi
    encoded=$(IFS=$'\x1f'; printf '%s' "${flags[*]}")
    profile=(
        --locked --manifest-path rust/Cargo.toml
        --profile dist --target "$target" --target-dir "rust/target/$variant"
    )
    CARGO_ENCODED_RUSTFLAGS="$encoded" cargo build "${profile[@]}"
    binary=rust/target/$variant/$target/dist/latch-rs
    version=$("$binary" version)
    [[ $version =~ ^latch\ v([0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9.-]+)?)$ ]]
    version=${BASH_REMATCH[1]}
    name="latch-rs-v$version-$target-$variant"
    dir=$tmp/$name
    mkdir "$dir"
    install -m 0755 "$binary" rust/packaging/install.sh "$dir/"
    install -m 0644 LICENSE rust/packaging/README.md skills/latch-agent/SKILL.md "$dir/"
    printf '%s\n' "$version" > "$dir/VERSION"
    printf '%s-%s\n' "$target" "$variant" > "$dir/TARGET"
    notices=$dir/THIRD_PARTY_NOTICES.txt
    # The same flags reuse the dependencies compiled for the binary.
    CARGO_ENCODED_RUSTFLAGS="$encoded" cargo run --quiet "${profile[@]}" \
        --example notices -- "$target" > "$notices"
    rust_docs=$(rustc --print sysroot)/share/doc/rust
    if [[ -f $rust_docs/COPYRIGHT-library.html ]]; then
        printf '\nRust standard library notices (HTML)\n' >> "$notices"
        cat "$rust_docs/COPYRIGHT-library.html" >> "$notices"
    fi
    if [[ $variant == static ]]; then
        for notice in /usr/share/doc/libc6/copyright /usr/share/common-licenses/LGPL-2.1; do
            if [[ -f $notice ]]; then
                printf '\nGNU C library (%s)\n' "${notice##*/}" >> "$notices"
                cat "$notice" >> "$notices"
            fi
        done
    fi
    (
        cd -- "$dir"
        sha256sum LICENSE README.md SKILL.md TARGET THIRD_PARTY_NOTICES.txt VERSION install.sh latch-rs > SHA256SUMS
        ./install.sh --verify
    )
    tar --sort=name --format=gnu --owner=0 --group=0 --numeric-owner \
        --mtime="@$epoch" --mode='u=rwX,go=rX' -C "$tmp" -cf - "$name" | gzip -n -9 > "$tmp/$name.tar.gz"
    (cd -- "$tmp" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
    mv -f -- "$tmp/$name.tar.gz" "$tmp/$name.tar.gz.sha256" "$out/"
    printf 'Built %s/%s.tar.gz\n' "$out" "$name"
done
