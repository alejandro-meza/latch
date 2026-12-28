# Contributing to latch

Use English for code, comments, messages, tests and documentation. The panel texts are in
`rust/locales/`, in English and Spanish.

## Reporting a problem

Open an issue with the output of `latch version` and `latch doctor`, the exact command and
what you expected. Remove passwords and tokens from any terminal output that you paste.

If the problem is a vulnerability, do not open an issue. Use **Security → Report a
vulnerability** in the GitHub repository.

## Building and testing

You need Linux x86-64, Rust 1.91 or later and Python 3.10 or later. Some tests need `tmux`.

```bash
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --manifest-path rust/Cargo.toml --all-targets --locked -- -D warnings
cargo test --manifest-path rust/Cargo.toml --locked
cargo build --manifest-path rust/Cargo.toml --locked --release

python3 -m venv .venv
.venv/bin/pip install pytest questionary
.venv/bin/python -m pytest -q rust/acceptance    # what each command promises
.venv/bin/python -m pytest -q rust/pilot         # integration and regressions
```

The Python suites test the release executable, so build it first. They use private
directories under `/tmp` and leave your own sessions alone.

If you change packaging or installation, also run:

```bash
./scripts/package-rust.sh && ./scripts/test-rust-packages.sh
```

The [development guide](rust/README.md) explains the architecture.

## What a change must keep

- A timeout never closes a session.
- Exit codes and the texts that agents read, such as `Session ID:`, are part of the
  interface. So is the [JSON contract](rust/README.md#json-contract-v1).
- The PTY and tmux modes accept the same commands.
- Session directories are private to the user, and `unsafe` code is forbidden.

Every behavior has a test. If you change one, update its row in
[guaranteed behavior](rust/acceptance/README.md).

## Documents that change together

- `README.md` and `README_es.md` say the same.
- `skills/latch/SKILL.md` describes the commands to agents. Update it with the command.
- `CHANGELOG.md` lists what a user can notice.
- `rust/src/logo/` is generated. Its [README](rust/src/logo/README.md) tells how.

The version is in `rust/Cargo.toml` and `rust/Cargo.lock`. Only `scripts/bump.py` changes it.

## Commit messages

Conventional Commits in English: `feat: …`, `fix: …`, `docs: …`.
