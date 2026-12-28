# Native acceptance suite

Black-box tests of the Latch binary. They need pytest, questionary, tmux and
Linux.

```sh
python3 -m venv /tmp/latch-acceptance
/tmp/latch-acceptance/bin/pip install pytest questionary
cargo build --manifest-path rust/Cargo.toml --locked --release
/tmp/latch-acceptance/bin/python -m pytest -q rust/acceptance
```

Set `LATCH_ACCEPTANCE_BINARY` to an absolute path to test another binary. The
default is `rust/target/release/latch-rs`. A missing binary or a missing tmux
stops the run. The version test reads the expected version from `rust/Cargo.toml`.

## Isolation

Each test gets a new home directly under `/tmp` and an environment built from
scratch, with private HOME, TMPDIR and TMUX_TMPDIR. TMUX, TMUX_PANE, LATCH_AGENT
and LATCH_RS_SOCKET never come from the user. Cleanup addresses tmux servers by
their socket inside that home, then signals only the processes whose HOME is
that home or a namespace inside it. It fails if any of them survives.
A program started by a test with an explicit environment and no HOME ends when
its terminal closes.

## How the tests use the binary

| Behavior | How the suite checks it |
|---|---|
| CLI commands | The binary with `LATCH_AGENT=acceptance`. Tests of the default target leave it unset |
| Session state and socket | `~/.latch-rs/NAME/.latch/` |
| Daemon working directory | `~/.latch-rs/NAME/` |
| Dedicated tmux server | `tmux -L latch-drive` with `TMUX_TMPDIR=~/.latch-rs/NAME` |
| A request through the client | A separate process, usually with `--json` |
| The `cwd`, `env` and `strip_ansi` request fields | Also one JSON request straight to the socket |
| Session status, adoption, lookup and removal | `sessions --json` and `kill` |
| Match and captured output | `found` and `output` from `expect --json` |
| Command failures | Exit code 1 and a message without a traceback or panic |
| The death of the daemon | A signal to the process that the kernel reports as the socket's peer |
| Sample output and environment variables | English text and placeholder values |

A program in raw mode reports the bytes it receives for key translation tests.
A program that draws in steps produces snapshots for incremental output tests.

## Guaranteed behaviors

Each scenario lists the tests that cover it. The first four tables list every
test in their respective modules. A scenario marked `Not applicable` must
give a reason in the Mapping column.

### cli

Tests in `test_cli_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| Run prints a session ID | `test_run_prints_a_session_id` | |
| Run finds the requested pattern | `test_run_expect_finds_the_pattern` | `run --expect` |
| Run warns on timeout and keeps the session | `test_run_expect_timeout_warns_and_keeps_the_session` | |
| Session list identifies the tmux backend | `test_run_tmux_is_listed_with_its_backend` | |
| Session listings escape control characters in commands | `test_session_list_escapes_control_characters` | `sessions` and `daemon status` |
| CLI errors escape control characters | `test_cli_error_escapes_control_characters` | JSON keeps the original text |
| Send preserves output for a later request | `test_send_reaches_a_later_expect` | Both backends |
| Fast replies remain available | `test_fast_reply_is_not_lost` | |
| Output strips ANSI escapes on request | `test_output_strips_ansi_on_request` | With a control that keeps the escapes |
| Expect waits for the pattern | `test_expect_blocks_until_the_pattern` | `expect`, both backends |
| Expect returns 2 on timeout and keeps the session | `test_expect_timeout_returns_2_and_keeps_the_session` | Both backends |
| Expect shows output captured before timeout | `test_expect_timeout_shows_the_capture` | Both backends |
| Session list includes new sessions | `test_sessions_lists_a_new_session` | |
| Kill removes the session and stops its program | `test_kill_removes_the_session`, `test_killed_session_ends_its_program` | Both backends |
| Daemon status reports an active daemon | `test_daemon_status_reports_active` | Needs `daemon status` |
| Kill returns 1 for an unknown session | `test_kill_of_an_unknown_id_returns_1` | |
| Daemon crash interrupts an active expect | `test_daemon_crash_during_expect` | |
| Send decodes escape sequences as keys | `test_send_decodes_typed_escapes`, `test_send_decodes_every_documented_escape` | Both backends |
| Raw send preserves the text | `test_send_raw_keeps_the_text` | Both backends |
| Send keeps unrecognized backslash sequences | `test_send_keeps_an_unknown_backslash` | The text the program receives |
| Send decodes an escaped backslash | `test_send_decodes_an_escaped_backslash` | The text the program receives |
| Run uses the caller's working directory | `test_run_uses_the_callers_directory` | Both backends |
| Run accepts an explicit `--cwd` | `test_run_cwd_option` | Absolute and relative, both backends |
| Run rejects a missing `--cwd` directory | `test_run_rejects_a_missing_cwd` | Both backends |
| PTY run uses the caller's environment | `test_run_uses_the_callers_environment`, `test_terminal_variables_of_the_caller_do_not_propagate` | |
| Tmux run uses the caller's environment | `test_run_uses_the_callers_environment`, `test_terminal_variables_of_the_caller_do_not_propagate` | |
| Daemon-only secrets stay out of sessions | `test_daemon_secret_does_not_leak` | Both backends |
| Screen shows previously read text | `test_screen_shows_text_that_was_already_read` | |
| Screen reads preserve pending output | `test_screen_keeps_pending_output` | |
| Screen shows only visible text | `test_screen_shows_only_the_visible_part` | |
| Screen responds during an active expect | `test_screen_answers_during_a_wait` | |
| Screen remains available after program exit | `test_screen_of_a_finished_program` | |
| Screen strips C1 controls on request | `test_screen_strips_c1_controls_on_request` | The screen request stays the same |
| Screen requires a tmux session | `test_screen_needs_a_tmux_session`, `test_screen_explains_a_daemon_that_predates_it` | Also a direct request, and a fake old daemon |
| Attach shows the session and forwards input | `test_attach_shows_the_session_and_types_into_it` | In a simulated terminal, like every attach test |
| Detaching keeps the session alive | `test_leaving_keeps_the_session` | |
| Attach forwards tmux shortcuts to the program | `test_tmux_shortcuts_reach_the_program` | |
| Attach works inside the user's tmux | `test_attach_inside_the_persons_tmux` | |
| Read-only attach drops input | `test_read_only_attach_drops_keys` | |
| Attach requires a tmux session | `test_attach_needs_a_tmux_session` | |
| Attach rejects an unknown session | `test_attach_to_an_unknown_id` | |
| Attach never starts a daemon | `test_attach_never_starts_a_daemon` | |
| Attach requires a terminal | `test_attach_needs_a_terminal` | |
| Attach rejects nesting inside a Latch session | `test_attach_refuses_to_nest_in_a_latch_session` | |
| Attach asks for a restart when the daemon is too old | `test_attach_explains_a_daemon_that_predates_it` | A fake old daemon |
| MCP setup waits for the settings directory lock | `test_mcp_setup_resumes_after_settings_lock_is_released` | Applies after the lock is released |

### daemon

Tests in `test_daemon_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| First request starts the daemon | `test_first_request_starts_the_daemon` | |
| Separate requests can send and read | `test_send_and_read_in_separate_requests` | Both backends |
| Session list reports live sessions | `test_listing_and_state` | `sessions --json` |
| Kill removes a session from the list | `test_kill_leaves_the_listing` | |
| Concurrent sessions have independent input and output | `test_two_sessions_are_independent` | Both backends |
| Daemon reports a pattern match | `test_remote_wait_matches` | `found` in the JSON reply |
| Daemon timeout keeps the session and captured output | `test_remote_wait_timeout_keeps_the_session` | `found` in the JSON reply |
| Daemon strips ANSI escapes on request | `test_daemon_strips_ansi_on_request` | Direct request |
| Unknown sessions return an error | `test_unknown_session_is_an_error` | Exit code 1, message and `not_found` |
| Daemon connection failures point to the log | `test_broken_reply_points_to_the_log`, `test_refused_connection_points_to_the_log` | Fake server on `LATCH_RS_SOCKET` |
| Sessions can start from a different directory | `test_session_starts_in_the_callers_directory`, `test_new_accepts_a_cwd_and_the_daemon_ignores_the_launchers` | |
| Missing working directory returns an error | `test_missing_directory_is_an_error` | Exit code 1 and an RPC error |
| Daemon logs startup and shutdown | `test_log_records_start_and_stop`, `test_log_records_a_signal` | The stop line names the client's PID |
| Restart preserves the previous log | `test_previous_log_is_kept` | |
| Logs omit session input | `test_sent_text_is_not_logged` | Also a value from the environment |
| Tmux sessions survive a daemon crash | `test_tmux_session_survives_a_daemon_crash` | |
| Lost PTY sessions report the daemon restart | `test_lost_pty_session_reports_the_restart` | Exit code 1 and the message |
| Sessions use the client's environment | `test_session_uses_the_clients_environment`, `test_new_without_env_uses_the_daemons` | |
| New files use the caller's umask | `test_session_uses_the_callers_umask` | Both backends with 022 and 077 reversed |

### pty-session

Tests in `test_pty_session_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| New sessions are live and registered | `test_new_session_is_alive_and_registered`, `test_program_sees_a_terminal` | `sessions --json` |
| Removed sessions become unknown | `test_removed_session_is_unknown` | `kill`, then `not_found` |
| Read returns empty when no output is pending | `test_read_without_pending_output` | Empty `output` |
| A sent line appears in the output | `test_echo_of_a_sent_line` | |
| Expect returns the matched output | `test_pattern_appears` | |
| Timeout keeps the session and partial output | `test_timeout_keeps_the_session_and_partial_output` | |
| Pattern matching can ignore ANSI escapes | `test_match_ignores_ansi_codes` | An escape inside the word, with a control |
| Kill stops the session process | `test_kill_stops_the_process` | The process no longer exists |
| ANSI stripping removes color codes | `test_colored_text_is_cleaned` | `output --strip-ansi` |
| Program starts in the requested directory | `test_program_starts_in_the_requested_directory` | |
| Missing working directory is rejected | `test_missing_directory_is_rejected` | Exit code 1 and no launch |
| Program uses an explicit environment | `test_explicit_environment` | Direct request with `env` |

### tmux-session

Tests in `test_tmux_session_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| A simple command produces readable output | `test_simple_command_output`, `test_missing_tmux_is_rejected` | |
| Arrow keys select a questionary menu option | `test_questionary_menu` | |
| Control keys reach the program | `test_control_keys_reach_the_program` | Bytes received by the program |
| Text and control keys arrive in order | `test_text_mixed_with_control_keys` | Bytes received by the program |
| Appends return only new output | `test_appended_output_is_incremental` | Two lines drawn in steps |
| A blank screen is followed by the full menu | `test_blank_screen_is_followed_by_the_whole_menu` | |
| An unchanged screen yields no new output | `test_unchanged_screen_is_empty` | |
| A redraw returns the full screen | `test_redrawn_screen_is_returned_whole` | |
| A finished program's pane retains its output | `test_finished_program_keeps_its_output` | |
| Program starts in the requested directory | `test_program_starts_in_the_requested_directory` | |
| Missing working directory is rejected | `test_missing_directory_is_rejected` | Exit code 1 and no launch |
| Rebuilt sessions remain usable | `test_rebuilt_session_is_operable` | Restart after SIGKILL |
| Only Latch sessions are rebuilt | `test_only_latch_sessions_are_rebuilt` | Restart after SIGKILL |
| Explicit environment excludes server variables | `test_explicit_environment_with_a_contaminated_server`, `test_environment_values_stay_out_of_command_lines` | Direct request with `env` |
| The tmux server keeps credentials out of its environment | `test_server_does_not_store_credentials` | `tmux show-environment` on the dedicated server |
| Panes opened directly in tmux inherit no credentials | `test_pane_opened_outside_latch_does_not_inherit_credentials` | `tmux split-window` on the dedicated server |
| The program that starts the server uses the caller's environment | `test_program_that_starts_the_server_keeps_the_callers_environment` | |
| A match after redraws returns the last screen | `test_match_after_redraws_returns_the_last_screen` | Alternate screen |
| Timeout on an animation returns one screen | `test_timeout_on_an_animation_returns_one_screen` | Alternate screen |
| Expect returns all text appended without a redraw | `test_text_added_during_a_wait_is_returned_whole` | |
| Cleared text stays out of the next read | `test_cleared_screen_is_not_read_again` | |
| Output beyond the visible screen is kept | `test_output_longer_than_the_screen_is_kept` | |
| A 250-character line stays intact | `test_line_wider_than_the_pane_is_not_split` | Also no trailing spaces |
| Attaching leaves the session size fixed | `test_attached_terminal_does_not_resize_the_session` | `test_larger_terminal_is_blank_around_the_session` covers the look of the spare area |
| Space around the session stays blank on a larger terminal | `test_larger_terminal_is_blank_around_the_session` | |
| CLI commands work during an attachment | `test_agent_works_while_a_person_is_attached` | |
| Attaching leaves no credentials behind | `test_attaching_leaves_no_credentials` | `tmux show-environment` on the dedicated server |
| Attach shows the final screen after program exit | `test_program_that_ends_while_attached` | |
| Killing a session releases the attached terminal | `test_kill_releases_the_attached_terminal` | |

### Default target and daemon administration

Tests in `test_default_cli_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| Version works without a daemon | `test_version_without_a_daemon` | Version read from `rust/Cargo.toml` |
| Default target uses the default namespace | `test_default_target`, `test_default_namespace_is_a_plain_agent` | |
| Invalid socket targets fail | `test_invalid_socket_never_falls_back`, `test_invalid_socket_never_starts_a_daemon`, `test_socket_without_a_listener_is_reported` | |
| Target selection follows flag precedence | `test_agent_flag_wins_over_the_variable`, `test_agent_and_socket_conflict` | |
| Status works without a daemon | `test_status_without_a_daemon` | |
| Status reports active sessions | `test_status_with_sessions`, `test_status_on_an_explicit_socket` | |
| Stop can be repeated and affects only the selected target | `test_stop_twice`, `test_stop_only_affects_the_selected_target` | |
| Invoking without a subcommand prints help | `test_without_a_subcommand_prints_help` | Symlinks named `latch` and `latch-rs` |

### Visible panes

Tests in `test_view_spec.py`. The caller uses a pane in a private tmux server.

| Scenario | Tests | Mapping |
|---|---|---|
| View opens a new window | `test_new_window` | |
| View can split the current window | `test_split` | Also the `-v` alias |
| View returns structured output on request | `test_structured_reply` | |
| View reports unavailable tmux | `test_tmux_unavailable` | No program, and no server |
| View rejects an empty command | `test_empty_command` | |

### The suite itself

Tests in `test_suite_spec.py`.

| Scenario | Tests | Mapping |
|---|---|---|
| Tests run without the Latch Python package | `test_no_python_latch_is_reachable` | Every test also checks the loaded modules |
| Tests leave existing sessions alone | `test_active_sessions_of_the_user_are_untouched` | A second private home plays the user |
| Scenario tables list real tests from their modules | `test_acceptance_scenarios_are_traced` | |

## Backend and daemon details

- A managed daemon starts in its namespace directory regardless of the
  directory from which it was launched.
- With `--tmux`, `\b` and `\n` reach the program as the Backspace and Enter keys
  (bytes `7f` and `0d`). The PTY backend sends `08` and `0a`.
