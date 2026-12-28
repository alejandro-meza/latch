use crate::Failure;
use crate::tmux::{TMUX_LABEL, escape_format, escape_separator};
use serde::Serialize;
use std::env;
use std::ffi::{OsStr, OsString};
use std::io::ErrorKind;
use std::path::Path;
use std::process::Command;

const START_TMUX: &str = "Fix: run tmux first, then run this command inside it.";
const PANE_FORMAT: &str = "#{pane_id} #{window_name}";

#[derive(clap::Args)]
pub struct Options {
    command: String,
    /// Split the current window instead of opening a new one.
    #[arg(long)]
    split: bool,
    /// With --split, place the new pane below instead of beside.
    #[arg(short, long)]
    vertical: bool,
}

#[derive(Serialize)]
pub struct Pane {
    pub pane_id: String,
    pub window_name: String,
    pub command: String,
}

impl Options {
    pub fn run(&self) -> Result<Pane, Failure> {
        let Some(name) = self.command.split_whitespace().next() else {
            return Err(Failure::new("usage", "Command must not be empty"));
        };
        if inside_latch_server() {
            return Err(unavailable(
                "This command is running inside Latch's own tmux server, which the user does not see.",
            ));
        }
        let sessions = tmux([OsStr::new("list-sessions")])?;
        if !sessions.ok {
            return Err(unavailable(&format!(
                "No tmux server is available: {}.",
                sessions.stderr
            )));
        }

        let cwd = env::current_dir()
            .map_err(|error| Failure::new("context", format!("Current directory: {error}")))?;
        // Without an explicit target tmux may fall back to the most recently used session.
        let caller = caller_pane();
        let mut args: Vec<OsString> = Vec::new();
        if self.split {
            args.push("split-window".into());
            args.push(if self.vertical { "-v" } else { "-h" }.into());
            if let Some(pane) = caller {
                args.extend(["-t".into(), pane]);
            }
        } else {
            args.push("new-window".into());
            args.extend(["-n".into(), escape_format(OsStr::new(name))]);
            if let Some(pane) = caller {
                args.extend(["-t".into(), format!("{}:", session_of(&pane)?).into()]);
            }
        }
        args.extend(["-P", "-F", PANE_FORMAT, "-c"].map(OsString::from));
        args.push(escape_format(cwd.as_os_str()));
        args.extend(["--".into(), OsString::from(&self.command)]);

        let opened = tmux(&args)?;
        match opened.stdout.trim_end_matches('\n').split_once(' ') {
            Some((pane_id, window_name)) if opened.ok => Ok(Pane {
                pane_id: pane_id.to_owned(),
                window_name: window_name.to_owned(),
                command: self.command.clone(),
            }),
            _ => Err(Failure::new(
                "view",
                format!("tmux could not open the pane: {}", opened.stderr),
            )),
        }
    }
}

struct Output {
    ok: bool,
    stdout: String,
    stderr: String,
}

/// Run tmux on the caller's own server, which it finds through TMUX or its default socket.
fn tmux<S: AsRef<OsStr>>(args: impl IntoIterator<Item = S>) -> Result<Output, Failure> {
    // -u keeps non-ASCII window names intact under a non-UTF-8 locale.
    let output = Command::new("tmux")
        .arg("-u")
        .args(args.into_iter().map(|arg| escape_separator(arg.as_ref())))
        .output()
        .map_err(|error| match error.kind() {
            ErrorKind::NotFound => {
                unavailable("tmux is not installed or not in PATH. Install it first.")
            }
            _ => unavailable(&format!("Cannot execute tmux: {error}.")),
        })?;
    Ok(Output {
        ok: output.status.success(),
        stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
        stderr: String::from_utf8_lossy(&output.stderr).trim().to_owned(),
    })
}

fn unavailable(reason: &str) -> Failure {
    Failure::new("tmux_unavailable", format!("{reason} {START_TMUX}"))
}

fn session_of(pane: &OsStr) -> Result<String, Failure> {
    let args = ["display-message", "-p", "-t"].map(OsStr::new);
    let format = OsStr::new("#{session_id}");
    let found = tmux(args.into_iter().chain([pane, format]))?;
    let session = found.stdout.trim();
    // tmux prints an empty line, not an error, when the pane is gone.
    if !found.ok || session.is_empty() {
        return Err(Failure::new(
            "view",
            format!("can't find the caller's pane: {}", pane.to_string_lossy()),
        ));
    }
    Ok(session.to_owned())
}

fn caller_pane() -> Option<OsString> {
    // A pane ID only means something on the server that TMUX names.
    env::var_os("TMUX").filter(|value| !value.is_empty())?;
    env::var_os("TMUX_PANE").filter(|value| !value.is_empty())
}

pub(crate) fn inside_latch_server() -> bool {
    env::var_os("TMUX").is_some_and(|value| is_latch_socket(&value))
}

fn is_latch_socket(tmux: &OsStr) -> bool {
    // TMUX holds "socket,pid,session".
    let value = tmux.to_string_lossy();
    let socket = value.split(',').next().unwrap_or_default();
    Path::new(socket).file_name() == Some(OsStr::new(TMUX_LABEL))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognizes_only_the_dedicated_server() {
        assert!(is_latch_socket(OsStr::new(
            "/tmp/tmux-1000/latch-drive,12,0"
        )));
        for other in [
            "",
            "/tmp/tmux-1000/default,12,0",
            "/tmp/latch-drive/work,12,0",
        ] {
            assert!(!is_latch_socket(OsStr::new(other)));
        }
    }
}
