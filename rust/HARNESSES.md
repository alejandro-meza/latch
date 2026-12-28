# Using Latch from an agent

The [shared skill](../skills/latch-agent/SKILL.md) explains how to control
a terminal from a shell tool. The project adapter selects a private
namespace and the native executable. It emits a
single [JSON response](README.md#json-contract-v1) per command.

See the [agent trials](HARNESS_VERIFICATION.md) for the six-command
challenge, individual CLI results and restrictions on unattended use.
They include structured Kimi and Cline runs and a scoped Codex MCP
experiment.

The optional [native MCP server](MCP.md) has a [reversible configuration
command](MCP_SETUP.md) for all ten hosts. The [MCP verification
report](MCP_HOSTS.md) covers discovery and tool calls separately.
The [live model report](MCP_MODELS.md) covers all ten native MCP trials.
The following matrix describes the shell integration.

## Prepare one project

With the [release package](DISTRIBUTION.md) installed, prepare an adapter
without Python. The wrapper follows client upgrades within its prefix.

```sh
latch-rs-ctl prepare codex /path/to/project
cd /path/to/project
./.latch-agents/codex doctor
```

For development, build the [Linux executable](README.md) first. This
alternative preparer uses Python 3.10+ with the standard library.
From the Latch checkout, substitute an existing project directory for
`/path/to/project` and any harness name in the table for `codex`.

```sh
python3 rust/pilot/prepare.py codex /path/to/project
cd /path/to/project
./.latch-agents/codex doctor
```

The preparer creates an executable, a short instruction file at
`.latch-agents/codex.md` and a copy of the common skill. It never edits
global settings or existing instruction files. Identical files are reused.
Conflicting files and symlinks on the installation path cause an error.
The wrapper uses an absolute path to this build. Keep it local to
this machine. Recreate the generated files if the checkout or prefix moves.
Review existing wrappers before switching between preparers.
Use a fresh project directory for a disposable trial.

The wrapper name combines the harness with a hash of the project's
absolute path when selecting its daemon. Different projects and different
harnesses get separate sessions. Parallel workers of the same harness in
one project share that namespace. Use a distinct `--agent` per worker
when running the binary directly. Each worker should close its own IDs.

If automatic skill loading is unavailable, give the harness this short
instruction, replacing `codex` as needed.

> Read `.latch-agents/codex.md` and the skill it references. Use
> `./.latch-agents/codex` from the project root for interactive commands.
> Check doctor first and close only sessions you created.

## Evidence on Linux · 2026-12-16

All ten installed CLIs returned help and version. All ten **generated
adapters** completed the PTY lifecycle with a private Rust daemon and only `cat` on PATH.
Discovery was checked separately with temporary profiles. The last column
reports observations from the installed tools. For these discovery checks,
no prompts were sent to models, no accounts were signed in and no user
settings were changed.

Each directory in the table contains `latch-agent/SKILL.md`.

| Harness | Installed version | Project skills directory | Local discovery result |
|---|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/skills) `claude` | 2.1.348 | `.claude/skills` | Initialization listed the skill as a command |
| [Codex](https://developers.openai.com/codex/skills/) `codex` | 0.177.4 | `.agents/skills` | `debug prompt-input` included the skill |
| [Kimi](https://moonshotai.github.io/kimi-cli/en/customization/skills.html) `kimi` | 2.10.1 | `.kimi/skills` | Accepted `--skills-dir .kimi/skills`. ACP required authentication before listing |
| Kilo `kilo` | 7.8.40 | `.agents/skills` | `debug skill` listed the skill |
| [OpenCode](https://opencode.ai/docs/skills) `opencode` | 2.4.5 | `.opencode/skills` | `--standalone api skill.list` returned an empty list. Use the explicit instruction above |
| [Cline](https://docs.cline.bot/customization/skills) `cline` | 3.0.76 | `.cline/skills` | ACP required authentication before listing |
| Goose `goose` | 1.62.0 | `.agents/skills` | `skills list` included the skill |
| [Pi](https://docs.pi.dev/latest/skills) `pi` | 1.10.0 | `.agents/skills` | RPC `get_commands` listed the skill with `--skill .agents/skills`. Use that flag |
| Lumo `lumo` | 0.6.4 | `.lumo/skills` | `vet --provider mock` went from zero to one personal skill. Count only |
| [Antigravity](https://antigravity.google/docs/skills/) `agy` | 1.5.31 | `.agents/skills` | ACP required authentication before listing |

The shell interface works without a Latch MCP server. Neither the package
installer nor project preparation changes the host's MCP profile.

## Repeat the checks

From the Latch checkout with all desired harnesses on PATH, run

```sh
.venv/bin/python rust/pilot/harnesses.py --json
.venv/bin/python rust/pilot/discovery.py
.venv/bin/python -m pytest -q rust/pilot/test_adapters.py
```

[Recorded discovery results](results/discovery.json) contain only versions,
project skill paths and inspection outcomes. The first command checks help
and versions. The second additionally runs the local inspections listed
above with fresh homes and disposable projects, including ACP initialization
and a session creation request without a prompt. Third-party binaries may
perform their own startup network checks. The last command exercises the
wrappers directly with a synthetic environment, without invoking harnesses.

To check that adapters do not disturb each other, build
[both packages](DISTRIBUTION.md#rebuild-and-test) and run

```sh
for variant in static dynamic; do
    LATCH_PILOT_BINARY="$PWD/rust/target/$variant/x86_64-unknown-linux-gnu/dist/latch-rs" \
        .venv/bin/python rust/pilot/check_concurrent_adapters.py
done
```

Each round starts one PTY and one tmux session for each of the ten
adapters. On 2026-12-16, with local builds of 0.3.0, three rounds per
binary exercised 120 sessions in total. Each adapter listed only its two
IDs, received its own text and could stop independently. Five agents
stayed live after the other five stopped.
