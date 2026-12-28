# Latch for Linux x86-64

The `latch` command supports PTY and tmux sessions, visible panes with
`view`, the [JSON v1 CLI](README.md#json-contract-v1) and seven native MCP
tools. Use [mcp-setup](MCP_SETUP.md) to preview or reverse registration for
any of the ten supported clients.

This checkout builds two local Linux x86-64 archives. Each contains the
client, daemon and [MCP server](MCP.md) in one executable, the installer
and manager, shared skill, MIT license, dependency notices and a SHA-256
manifest. No release is published by the build. An existing `latch`
command from another installation stays in place.

## Choose a package

For a new Linux x86-64 host, try the static archive first. Use the smaller
dynamic archive on a compatible host. The dynamic binary built here
references glibc symbols up to GLIBC_2.39. The static PIE has no dynamic
library dependencies. Both require the system tmux command for panes.
The installer requires Bash, GNU coreutils, cmp and flock.

The sizes below are of a local 0.7.2 build, from Rust 1.100.1 on Linux
x86-64 with glibc 2.43. They are in bytes.

| Profile | Executable | Reduction | Archive including notices |
|---|---:|---:|---:|
| Cargo release | 6,826,072 | — | — |
| dist, dynamic | 3,507,616 | 48.6% | 1,577,054 |
| dist, static | 4,645,720 | 31.9% | 2,094,989 |

Each build writes a `.sha256` file next to its archive.

## Install from the checkout

```sh
./install.sh
latch version
```

This builds the static archive and installs it under `~/.local`. It needs the
[build requirements](#rebuild-and-test) below. Use `--prefix DIR` for another
prefix. `./uninstall.sh [--prefix DIR]` removes that installation through
`latch-rs-ctl` and keeps session data. Neither script
touches a `latch` that comes from somewhere else.

## Install and try a local build

After building, run these commands from the checkout root. When receiving
an archive from someone else, obtain a trusted checksum independently
before running the installer. The local digest files check integrity.
This distribution has no publisher signature.

```sh
cd rust/dist
pkg=latch-rs-v0.7.2-x86_64-unknown-linux-gnu-static
sha256sum --check "$pkg.tar.gz.sha256"
tar -xzf "$pkg.tar.gz"
"./$pkg/install.sh" --verify
"./$pkg/install.sh"
"$HOME/.local/bin/latch-rs-ctl" exec trial -- latch --json doctor
```

Use `./install.sh --prefix /absolute/path` from the **extracted package**
to select a custom prefix. The [package guide](packaging/README.md)
covers project preparation, running a single command or shell with the
packaged client, and removal. The [JSON contract](README.md#json-contract-v1) and
[harness matrix](HARNESSES.md) describe supported operations.

The installer manages `latch`, `latch-rs` and `latch-rs-ctl` beneath
`PREFIX/bin`. It never replaces a `latch` that it does not manage. In that
case it reports the conflict and installs the other two. Each installation
serves only the user who installed it. On install or upgrade, the installer
sets the user-owned `PREFIX/lib/latch-rs` directory to mode 0700.
A release ID combines the version from the built binary and the first
16 hex digits of the manifest hash. New files are staged on the same
filesystem. A prefix lock serializes changes and an atomic link
replacement selects the client.
After 30 seconds of waiting for the lock, the installer or manager reports
the locked prefix and exits. Running the same installer again reuses the
release.

- **Return from a scoped command or shell** by exiting it. `latch-rs-ctl exec`
  changes PATH and selects an agent only in the child.
- **Return to an earlier Rust client** with `latch-rs-ctl rollback`.
  The previous and current release links swap. Running daemons and MCP servers
  hold shared locks on their executables and keep serving existing sessions.
  After a session owner has finished, stopping that namespace allows the
  selected build to start on next use. The `latch` launcher stays and follows
  the active release. A manager from a release that predates it does not remove
  it on uninstall. Roll forward first, or delete the dangling link.
- **Remove the Rust installation** with `latch-rs-ctl uninstall`. Removal
  first checks every installed release and takes exclusive locks on the
  binaries. Finish scoped commands, close MCP connections and stop the
  relevant managed agents first. Remove any managed MCP registrations
  with `mcp-setup HOST --file PATH --remove` before uninstalling.
  The manager leaves project adapters
  and runtime data intact.

## Rebuild and test

On an x86-64 GNU/Linux build host with Cargo, a C linker, static glibc
development files, GNU tar and gzip, run the commands below. Only the second
one, which tests the packages, needs Python 3.10+.

```sh
./scripts/package-rust.sh
./scripts/test-rust-packages.sh
```

Cargo also reads configuration from the parent directories of the checkout.
The build stops if another user owns a `.cargo` directory or a `rust-toolchain`
file in one of them, as can happen below `/tmp`.

The build accepts `dynamic`, `static` or `both` (the default). It uses
`Cargo.lock`, a dedicated size-optimized profile, fat LTO, one codegen
unit and stripped symbols. Unwinding stays enabled. Each archive has
normalized ordering, modes, ownership and timestamps. Compiler paths
for the workspace, Cargo cache and Rust toolchain are remapped. The default epoch
is zero. Set `SOURCE_DATE_EPOCH` to use a fixed release timestamp. Local
outputs under `rust/dist/` are ignored by Git.

The build collects third-party license texts from Cargo's resolved
dependency graph and includes available toolchain and system notices.
The same compiler, target, libraries, local notices and source inputs
are needed to reproduce these bytes. Changing the host or Rust toolchain
can change the result.

For the full integration run, follow the [isolated setup](README.md#isolated-tests)
and install tmux. Then run

```sh
./scripts/test-rust-packages.sh --full
```

This repeats the pilot suite against each extracted binary. With both
archives present, it also keeps a PTY and a tmux session open across
upgrade and rollback, and verifies that a `latch` command that the
installer does not manage stays intact. The tests use private temporary
homes and tmux directories.

## Linux compatibility

Prefer the **static** binary for Debian 12 and Alpine. The following
checks ran the extracted client, daemon and a real PTY in local x86-64
containers on one kernel. They cover the executable only. The installer
still needs Bash, GNU coreutils, cmp and flock. The minimal images had
no tmux. The full suites ran on Ubuntu 24.04 with tmux 3.4.
These results are from 2026-12-20, with a preview build of version 0.3.0.

| Userspace | Static | Dynamic |
|---|---|---|
| Ubuntu 24.04, glibc 2.39 | Full suite | Full suite |
| Debian 12, glibc 2.36 | PTY passed | PTY passed with a loader warning on stderr |
| Debian 13, glibc 2.41 | PTY passed | PTY passed |
| Alpine 3.24.0, musl 1.2.6 | PTY passed | GNU loader unavailable |

On Debian 12 the dynamic executable has a weak reference to GLIBC_2.39.
The loader prints a warning before main. Read JSON from stdout alone.
The native PTY helper reports setup and exec errors on a separate
channel so the loader warning no longer prevents startup.

To repeat the checks with the same images already present locally,
run these commands from the repository root. The script uses Docker
with pulls disabled, no network, a read-only root and a temporary home.

```sh
bookworm=node@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
trixie=python@sha256:2f17fc044b579bab302c2e8054d3a686e2cb9a83de48e70534b94cd8ebbe06a9
alpine=alpine@sha256:a2d49ea686c2adfe3c992e47dc3b5e7fa6e6b5055609400dc2acaeb241c829f4
./scripts/test-rust-linux.sh rust/dist/*-static.tar.gz "$bookworm" "$trixie" "$alpine"
./scripts/test-rust-linux.sh rust/dist/*-dynamic.tar.gz "$bookworm" "$trixie"
```

## Local verification record

On 2026-12-20, a repeated `./scripts/package-rust.sh` of a preview build,
version 0.3.0, reproduced both archives byte for byte. On Ubuntu 24.04 with
tmux 3.4, the isolated `./scripts/test-rust-packages.sh --full` run passed 15
installer tests and 269 integration tests per extracted package.

The container checks above passed for both builds on Debian 12 and 13
and for the static build on Alpine 3.24. Debian 12 emitted the documented
dynamic loader warning. These measurements cover
x86-64 only.
