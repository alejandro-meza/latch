#!/usr/bin/env bash
# Verify and exercise the files consumers actually extract.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
full=false
if [[ ${1:-} == --full ]]; then full=true; shift; fi
if (($# == 0)); then set -- rust/dist/latch-rs-*.tar.gz; fi
tmp=$(mktemp -d /tmp/latch-archives-XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
packages=()
for file in "$@"; do
    name=$(basename -- "$file" .tar.gz)
    (cd -- "$(dirname -- "$file")" && sha256sum --check --strict "$name.tar.gz.sha256")
    tar -xzf "$file" -C "$tmp"
    "$tmp/$name/install.sh" --verify
    packages+=("$tmp/$name")
    LATCH_PACKAGE="$tmp/$name" python3 -B -m unittest discover -s rust/packaging -v
done

if "$full"; then
    # Each suite creates fresh private homes. Avoid sharing a pytest cache.
    jobs=()
    for package in "${packages[@]}"; do
        (
            export LATCH_PILOT_BINARY="$package/latch-rs"
            .venv/bin/python -m pytest -p no:cacheprovider -q rust/pilot --tb=short -ra
        ) > "$package.log" 2>&1 &
        jobs+=("$!")
    done
    result=0
    for i in "${!jobs[@]}"; do
        wait "${jobs[i]}" || result=1
        echo "Results for ${packages[i]##*/}"
        cat "${packages[i]}.log"
    done
    if ((result)); then exit 1; fi
    if ((${#packages[@]} == 2)); then
        .venv/bin/python rust/pilot/check_transition.py "${packages[@]}"
    fi
fi
