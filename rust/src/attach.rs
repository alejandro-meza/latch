//! Hand the caller's terminal to a tmux session until the person leaves.
use crate::{Failure, drive, rpc, target::Target, tmux, view};
use serde::Deserialize;
use serde_json::json;
use std::{
    io::{Error, ErrorKind, IsTerminal, stdin, stdout},
    os::unix::process::CommandExt,
    process::Command,
};

#[derive(Deserialize)]
struct Place {
    socket: String,
    session: String,
}

/// Return only on failure: tmux replaces this process.
pub fn run(target: &Target, id: &str, read_only: bool) -> Failure {
    match command(target, id, read_only) {
        Ok(mut command) => cannot_execute(&command.exec()),
        Err(failure) => failure,
    }
}

/// Check that the session can be attached and return the client to execute.
pub fn command(target: &Target, id: &str, read_only: bool) -> Result<Command, Failure> {
    let place = prepare(target, id)?;
    Ok(tmux::attach_command(
        &place.socket,
        &place.session,
        read_only,
    ))
}

pub fn cannot_execute(error: &Error) -> Failure {
    if error.kind() == ErrorKind::NotFound {
        return Failure::new(
            "tmux_unavailable",
            "tmux is not installed or not in PATH. Install it first.",
        );
    }
    Failure::new("tmux_unavailable", format!("Cannot execute tmux: {error}"))
}

fn prepare(target: &Target, id: &str) -> Result<Place, Failure> {
    if view::inside_latch_server() {
        return Err(Failure::new(
            "usage",
            "This command is running inside a latch session. Run it in another terminal.",
        ));
    }
    if !stdin().is_terminal() || !stdout().is_terminal() {
        return Err(Failure::new(
            "usage",
            "attach needs a terminal. It is for people: use send, expect and output instead.",
        ));
    }
    // Not `Target::call`: a daemon started now would have no session to show.
    let Some(stream) = target.open().map_err(rpc::transport)? else {
        return Err(Failure::new(
            "not_found",
            format!("No daemon is running, so session '{id}' cannot be attached"),
        ));
    };
    rpc::exchange(stream, json!({"action":"attach","session_id":id}))
        .map_err(|failure| drive::explain_old_daemon(failure, "attach"))
}
