use crate::{
    Command, DaemonAction, Failure, attach, keys, rpc,
    session::cleaned,
    target::{Target, probe_runtime},
    text::escape_controls,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::BTreeMap, env};

#[derive(Deserialize)]
struct Ack {
    ok: bool,
}
#[derive(Deserialize)]
struct Output {
    output: String,
}
#[derive(Deserialize)]
struct Started {
    session_id: String,
}

#[derive(Deserialize, Serialize)]
pub struct Session {
    pub id: String,
    pub command: String,
    pub alive: bool,
    pub backend: String,
    #[serde(default)]
    adopted: bool,
}

#[derive(Deserialize)]
pub struct Listing {
    pub sessions: Vec<Session>,
}

#[derive(Deserialize, Serialize)]
pub struct Capture {
    #[serde(skip_serializing_if = "Option::is_none")]
    found: Option<bool>,
    output: String,
    #[serde(skip_serializing)]
    reason: Option<String>,
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum Reply {
    Version {
        version: &'static str,
    },
    Doctor(Value),
    Stopped {
        stopped: bool,
        #[serde(skip)]
        was_running: bool,
    },
    Status {
        running: bool,
        daemon: Option<&'static str>,
        sessions: Vec<Session>,
        /// Absent when the process of the daemon is unknown.
        #[serde(skip_serializing_if = "Option::is_none")]
        outdated: Option<bool>,
    },
    Sessions {
        sessions: Vec<Session>,
    },
    Ack {
        session_id: String,
    },
    Capture {
        session_id: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        backend: Option<&'static str>,
        #[serde(flatten)]
        capture: Capture,
    },
}

fn pattern_label(pattern: &str) -> String {
    let quote = if pattern.contains('\'') && !pattern.contains('"') {
        '"'
    } else {
        '\''
    };
    let escaped = pattern
        .replace('\\', "\\\\")
        .replace(quote, &format!("\\{quote}"))
        .replace('\n', "\\n")
        .replace('\t', "\\t")
        .replace('\r', "\\r");
    format!("{quote}{escaped}{quote}")
}

fn caller_env() -> Result<BTreeMap<String, String>, String> {
    let mut vars = BTreeMap::new();
    for (name, value) in env::vars_os() {
        let key = name
            .into_string()
            .map_err(|_| "Non-UTF-8 environment key")?;
        if !matches!(
            key.as_str(),
            "TMUX" | "TMUX_PANE" | "COLUMNS" | "LINES" | "LATCH_RS_SOCKET" | "LATCH_AGENT"
        ) {
            vars.insert(
                key,
                value
                    .into_string()
                    .map_err(|_| "Non-UTF-8 environment value")?,
            );
        }
    }
    Ok(vars)
}

fn caller_umask() -> Option<u32> {
    let status = std::fs::read("/proc/self/status").ok()?;
    let value = status
        .split(|&byte| byte == b'\n')
        .find_map(|line| line.strip_prefix(b"Umask:"))?;
    u32::from_str_radix(std::str::from_utf8(value).ok()?.trim(), 8).ok()
}

fn read(target: &Target, id: &str, strip: bool) -> Result<String, Failure> {
    let out: Output = target.call(json!({"action":"output","session_id":id,"strip_ansi":strip}))?;
    Ok(out.output)
}

fn screen(target: &Target, id: &str, strip: bool) -> Result<String, Failure> {
    // A separate action: an older daemon would ignore a new field of `output`
    // and consume the pending text.
    let out: Output = target
        .call(json!({"action":"screen","session_id":id}))
        .map_err(|failure| explain_old_daemon(failure, "--screen"))?;
    Ok(if strip {
        cleaned(&out.output, true).into_owned()
    } else {
        out.output
    })
}

/// A daemon that predates an action answers that the request is invalid.
pub fn explain_old_daemon(mut failure: Failure, feature: &str) -> Failure {
    if failure.message == "Invalid RPC request" {
        failure.message = format!(
            "The running daemon does not support {feature}. Restart it with \
             `latch daemon stop`, which ends its sessions"
        );
    }
    failure
}

fn wait(
    target: &Target,
    id: &str,
    pattern: &str,
    timeout: u32,
    strip: bool,
) -> Result<Capture, Failure> {
    #[derive(Deserialize)]
    struct Wait {
        found: bool,
        output: String,
        reason: Option<String>,
    }
    let wait: Wait = target.call(json!({
        "action": "wait_for",
        "session_id": id,
        "pattern": pattern,
        "timeout": timeout,
        "strip_ansi": strip,
    }))?;
    Ok(Capture {
        found: Some(wait.found),
        output: wait.output,
        reason: wait.reason,
    })
}

/// Never use `Target::call` here: it would start a managed daemon that exits
/// between the probe and the listing.
fn status(target: &Target) -> Result<Reply, Failure> {
    let active = || -> Result<Option<Reply>, Failure> {
        let Some(stream) = target.open().map_err(rpc::transport)? else {
            return Ok(None);
        };
        let daemon = probe_runtime(stream).ok_or_else(|| rpc::transport("no reply to ping"))?;
        let Some(stream) = target.open().map_err(rpc::transport)? else {
            return Ok(None);
        };
        let Listing { sessions } = rpc::exchange(stream, json!({"action":"list"}))?;
        Ok(Some(Reply::Status {
            running: true,
            daemon: Some(daemon),
            sessions,
            outdated: target.outdated(),
        }))
    };
    let reply = match active() {
        // The daemon exited while answering.
        Err(_) if matches!(target.open(), Ok(None)) => None,
        result => result?,
    };
    Ok(reply.unwrap_or(Reply::Status {
        running: false,
        daemon: None,
        sessions: Vec::new(),
        outdated: None,
    }))
}

pub fn execute(target: &Target, cmd: &Command) -> Result<Reply, Failure> {
    match cmd {
        Command::Version
        | Command::Mcp { .. }
        | Command::McpSetup(_)
        | Command::View(_)
        | Command::Skill { .. }
        | Command::Language { .. } => {
            unreachable!("offline command")
        }
        Command::Doctor => Ok(Reply::Doctor(target.doctor())),
        Command::Daemon {
            action: DaemonAction::Status,
        } => status(target),
        Command::Stop
        | Command::Daemon {
            action: DaemonAction::Stop,
        } => {
            let was_running = target.stop().map_err(|e| Failure::new("stop", e))?;
            Ok(Reply::Stopped {
                stopped: true,
                was_running,
            })
        }
        Command::Sessions => {
            let Listing { sessions } = target.call(json!({"action":"list"}))?;
            Ok(Reply::Sessions { sessions })
        }
        Command::Attach { id, read_only } => Err(attach::run(target, id, *read_only)),
        Command::Kill { id } | Command::Send { id, .. } => {
            let request = if let Command::Send {
                keys, raw, enter, ..
            } = cmd
            {
                let text = if *raw {
                    keys.clone()
                } else {
                    keys::decode(keys)
                };
                if *enter {
                    json!({"action":"sendline","session_id":id,"line":text})
                } else {
                    json!({"action":"send","session_id":id,"keys":text})
                }
            } else {
                json!({"action":"kill","session_id":id})
            };
            let ack: Ack = target.call(request)?;
            if !ack.ok {
                return Err(Failure::new("daemon", "Daemon rejected request"));
            }
            Ok(Reply::Ack {
                session_id: id.clone(),
            })
        }
        Command::Output {
            id,
            strip_ansi,
            screen: current,
        } => Ok(Reply::Capture {
            session_id: id.clone(),
            backend: None,
            capture: Capture {
                found: None,
                output: if *current {
                    screen(target, id, *strip_ansi)?
                } else {
                    read(target, id, *strip_ansi)?
                },
                reason: None,
            },
        }),
        Command::Expect {
            id,
            pattern,
            timeout,
            strip_ansi,
        } => Ok(Reply::Capture {
            session_id: id.clone(),
            backend: None,
            capture: wait(target, id, pattern, *timeout, *strip_ansi)?,
        }),
        Command::Run {
            command,
            tmux,
            cwd,
            timeout,
            expect,
            strip_ansi,
        } => {
            let backend = if *tmux { "tmux" } else { "pty" };
            let directory = match cwd {
                Some(path) => std::path::absolute(path),
                None => env::current_dir(),
            }
            .map_err(|e| Failure::new("context", e.to_string()))?;
            let cwd = directory
                .to_str()
                .ok_or_else(|| Failure::new("context", "Non-UTF-8 directory"))?;
            let pattern = expect.as_deref().filter(|s| !s.is_empty());
            let mut request = json!({
                "action": "new",
                "command": command,
                "backend": backend,
                "cwd": cwd,
                "timeout": timeout,
                "env": caller_env().map_err(|e| Failure::new("context", e))?,
            });
            if let Some(pattern) = pattern {
                request["pattern"] = json!(pattern);
            }
            if let Some(mask) = caller_umask() {
                request["umask"] = json!(mask);
            }
            let Started { session_id: id } = target.call(request)?;
            // Preserve the ID even if the second RPC fails after creation.
            let capture = (|| {
                let mut result = match pattern {
                    Some(pattern) => wait(target, &id, pattern, *timeout, *strip_ansi)?,
                    None => Capture {
                        found: None,
                        output: String::new(),
                        reason: None,
                    },
                };
                if result.output.is_empty() && result.reason.as_deref() != Some("eof") {
                    result.output = read(target, &id, false)?;
                }
                Ok(result)
            })()
            .map_err(|mut e: Failure| {
                e.session_id = Some(id.clone());
                e
            })?;
            Ok(Reply::Capture {
                session_id: id,
                backend: Some(backend),
                capture,
            })
        }
    }
}

impl Reply {
    pub fn status(&self) -> (u8, Option<&'static str>) {
        match self {
            Self::Doctor(d) if d["ready"] != true => (1, Some("unavailable")),
            Self::Capture {
                capture, backend, ..
            } if capture.found == Some(false) => {
                if capture.reason.as_deref() == Some("eof") {
                    (1, Some("eof"))
                } else {
                    (if backend.is_some() { 0 } else { 2 }, Some("timeout"))
                }
            }
            _ => (0, None),
        }
    }

    pub fn display(&self, cmd: &Command) {
        match self {
            Self::Version { version } => println!("latch v{version}"),
            Self::Doctor(d) => println!(
                "Socket: {}\nRunning: {}\nDaemon: {}\ntmux: {}\nReady: {}",
                d["socket"], d["running"], d["daemon"], d["tmux"], d["ready"]
            ),
            Self::Stopped { was_running, .. } => match cmd {
                Command::Daemon { .. } if *was_running => println!("\n  ✓ Daemon stopped.\n"),
                Command::Daemon { .. } => println!("\n  Daemon was not running.\n"),
                _ => println!("Agent daemon stopped."),
            },
            Self::Status { running: false, .. } => println!("\n  ○ Daemon not running\n"),
            Self::Status {
                sessions, outdated, ..
            } => {
                let alive = sessions.iter().filter(|s| s.alive).count();
                println!(
                    "\n  ● Daemon active — {} session(s) ({alive} alive)\n",
                    sessions.len()
                );
                for s in sessions {
                    let state = if s.alive { "alive" } else { "dead" };
                    let adopted = if s.adopted { " (adopted)" } else { "" };
                    println!(
                        "    {}  {}  {state}{adopted}",
                        s.id,
                        escape_controls(&s.command, false)
                    );
                }
                if !sessions.is_empty() {
                    println!();
                }
                if *outdated == Some(true) {
                    println!(
                        "  ▲ It runs another build of latch. Stop it with `latch daemon stop`, \
                         which ends its\n    sessions. The next command starts the installed one.\n"
                    );
                }
            }
            Self::Sessions { sessions } => {
                println!();
                if sessions.is_empty() {
                    println!("No active sessions.");
                }
                for s in sessions {
                    let state = if s.alive { "alive" } else { "dead" };
                    let adopted = if s.adopted { ", adopted" } else { "" };
                    println!(
                        "  {}  {}  {state}  ({}{adopted})",
                        s.id,
                        escape_controls(&s.command, false),
                        s.backend
                    );
                }
                println!();
            }
            Self::Ack { session_id: id } => {
                if matches!(cmd, Command::Kill { .. }) {
                    println!("\n  ✓ Session {id} terminated.\n");
                } else {
                    println!("  ✓ Sent to {id}");
                }
            }
            Self::Capture {
                session_id: id,
                capture,
                ..
            } => {
                match cmd {
                    Command::Run {
                        command,
                        tmux,
                        expect,
                        strip_ansi,
                        ..
                    } => {
                        let label = if *tmux { "tmux pane" } else { "PTY session" };
                        println!("\nStarting {label}: {command}\n  ✓ Session {id} started");
                        if let Some(pattern) = expect.as_deref().filter(|s| !s.is_empty()) {
                            capture.show_wait(None, pattern, *strip_ansi);
                        }
                    }
                    Command::Expect {
                        pattern,
                        strip_ansi,
                        ..
                    } => capture.show_wait(Some(id), pattern, *strip_ansi),
                    Command::Output { .. } if capture.output.is_empty() => {
                        println!("(no new output)")
                    }
                    _ => (),
                }
                if !capture.output.is_empty() {
                    println!("{}", capture.output.replace("\r\n", "\n"));
                }
                match cmd {
                    Command::Run { .. } => println!("\n  Session ID: {id}\n"),
                    Command::Expect { .. } => println!(),
                    _ => (),
                }
            }
        }
    }
}

impl Capture {
    fn show_wait(&self, id: Option<&str>, pattern: &str, strip: bool) {
        let label = pattern_label(pattern);
        let note = if strip { " (no ANSI)" } else { "" };
        match id {
            None => println!("  Waiting for: {label}{note}"),
            Some(id) => println!("\n  Waiting for {label}{note} in session {id}"),
        }
        if self.found == Some(true) {
            println!("  ✓ Pattern found");
        } else if self.reason.as_deref() == Some("eof") {
            println!("  ✗ Session ended before the pattern appeared");
            if !self.output.is_empty() {
                println!("  Captured before EOF:");
            }
        } else {
            println!("  ⚠ Timeout — session still active");
            if !self.output.is_empty() {
                println!("  Captured before timeout:");
            }
        }
    }
}
