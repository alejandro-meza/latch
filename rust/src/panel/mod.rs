//! The panel for a person: what `latch` opens without arguments in a terminal.
//! It reads the state itself and changes things only through latch commands.
mod screens;
mod state;
mod terminal;

use std::{
    env,
    io::{IsTerminal, stdin, stdout},
    process::ExitCode,
};

/// Variables that agents set for the commands they run.
const AGENTS: [&str; 6] = [
    "CLAUDECODE",
    "CLAUDE_CODE_CHILD_SESSION",
    "CODEX_TOOL_CALL_ID",
    "CODEX_THREAD_ID",
    "KILO_PID",
    "AI_AGENT",
];

/// Whether a person is there to use it. An agent must never wait for keys.
pub fn wanted() -> bool {
    stdin().is_terminal()
        && stdout().is_terminal()
        && env::var_os("TERM").is_some_and(|term| !term.is_empty() && term != "dumb")
        && env::var_os("LATCH_NO_MENU").is_none_or(|value| value != "1")
        && AGENTS.iter().all(|name| env::var_os(name).is_none())
}

pub fn run() -> ExitCode {
    match screens::open() {
        Ok(None) => ExitCode::SUCCESS,
        Ok(Some(signal)) => ExitCode::from(128 + signal),
        Err(message) => {
            eprintln!("latch: {message}");
            ExitCode::FAILURE
        }
    }
}
