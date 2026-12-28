# Changelog

Changes that a user can notice. Versions follow [semantic versioning](https://semver.org).
Before 1.0, a minor version can break compatibility, and its entry says so.

## 0.7.2 - 2026-12-28

First public release.

- Sessions in a real terminal that stay open between commands: `run`, `send`, `expect`,
  `output`, `kill` and `sessions`, with a PTY or a hidden tmux.
- `latch attach` joins a tmux session from your terminal, and `latch view` opens a program in
  your own tmux.
- A panel in English and Spanish: run `latch` without arguments.
- `latch skill` installs the skill that teaches agents to use latch.
- `--json` for scripts, namespaces for parallel workers and an optional MCP server.
