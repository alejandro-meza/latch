mod attach;
mod daemon;
mod drive;
mod keys;
mod language;
mod logo;
mod mcp;
mod panel;
mod pty;
mod rpc;
mod session;
mod skill;
mod target;
mod text;
mod tmux;
mod view;

use clap::{Parser, Subcommand, ValueEnum, error::ErrorKind};
use serde::Serialize;
use serde_json::{Value, json};
use std::{env, process::ExitCode};
use target::Target;
use text::escape_controls;

#[derive(Parser)]
#[command(
    name = "latch-rs",
    about = "Control interactive programs. Uses the private namespace 'default' unless --agent NAME, LATCH_AGENT or an explicit LATCH_RS_SOCKET selects another daemon."
)]
struct Cli {
    /// Emit one compact JSON object, including on error.
    #[arg(long, global = true)]
    json: bool,
    /// Private agent namespace. Starts the native daemon on demand.
    #[arg(long, global = true)]
    agent: Option<String>,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Preview, apply or remove a host-specific MCP registration.
    McpSetup(mcp::setup::Options),
    /// Serve private MCP tools over stdio using an operator-owned configuration.
    Mcp {
        #[arg(long)]
        config: std::path::PathBuf,
    },
    /// Inspect the selected runtime without starting it.
    Doctor,
    /// Stop the selected private agent daemon and its sessions.
    Stop,
    /// Show the selected daemon without starting it, or stop it.
    Daemon { action: DaemonAction },
    /// Print the version.
    Version,
    /// List sessions on the selected daemon.
    Sessions,
    /// Start a session and print its ID and startup output.
    Run {
        command: String,
        #[arg(long)]
        tmux: bool,
        #[arg(long)]
        cwd: Option<std::path::PathBuf>,
        #[arg(long)]
        expect: Option<String>,
        #[arg(long, default_value_t = 30)]
        timeout: u32,
        #[arg(long)]
        strip_ansi: bool,
    },
    /// Send keystrokes without reading the reply.
    Send {
        id: String,
        keys: String,
        #[arg(short = 'e', long)]
        enter: bool,
        /// Disable escape decoding.
        #[arg(long)]
        raw: bool,
    },
    /// Drain pending output, or show the current screen.
    Output {
        id: String,
        #[arg(long)]
        strip_ansi: bool,
        /// Show the visible tmux screen without consuming output. Needs `run --tmux`.
        #[arg(long)]
        screen: bool,
    },
    /// Wait for a regex. A timeout returns 2 and keeps the session.
    Expect {
        id: String,
        pattern: String,
        #[arg(long, default_value_t = 30)]
        timeout: u32,
        #[arg(long)]
        strip_ansi: bool,
    },
    /// Open a `run --tmux` session in this terminal. Press Ctrl-] to leave it running.
    Attach {
        id: String,
        /// Watch without sending what you type.
        #[arg(long)]
        read_only: bool,
    },
    /// Close a session.
    Kill { id: String },
    /// Install the skill that teaches agents to use latch. Uses no daemon.
    Skill {
        #[command(subcommand)]
        action: skill::Action,
    },
    /// Show or choose the language of the panel that `latch` opens without arguments.
    Language { code: Option<String> },
    /// Open a program in a visible pane of your own tmux. Uses no daemon or session.
    View(view::Options),
}

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum DaemonAction {
    /// Show whether the daemon is running and list its sessions.
    Status,
    /// Stop the daemon and its sessions.
    Stop,
}

#[derive(Debug, Serialize)]
struct Failure {
    code: &'static str,
    message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    session_id: Option<String>,
}

impl Failure {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            session_id: None,
        }
    }
}

fn execute(cli: &Cli) -> Result<drive::Reply, Failure> {
    if matches!(cli.command, Command::Version) {
        return Ok(drive::Reply::Version {
            version: env!("CARGO_PKG_VERSION"),
        });
    }
    if cli.json && matches!(cli.command, Command::Attach { .. }) {
        return Err(Failure::new("usage", "attach cannot be used with --json"));
    }
    let agent = match cli.agent.as_deref() {
        Some(name) => Some(name.to_owned()),
        None => env::var_os("LATCH_AGENT")
            .map(|v| {
                v.into_string()
                    .map_err(|_| Failure::new("target", "Invalid agent name"))
            })
            .transpose()?,
    };
    let target = Target::resolve(agent.as_deref()).map_err(|s| Failure::new("target", s))?;
    drive::execute(&target, &cli.command)
}

/// Commands that use no daemon. Return the JSON reply and the text for a person.
fn offline(cli: &Cli) -> Option<Result<(Value, String), Failure>> {
    let (name, run): (_, &dyn Fn() -> Result<(Value, String), Failure>) = match &cli.command {
        Command::View(options) => ("view", &|| {
            let pane = options.run()?;
            let text = format!(
                "\nOpening in tmux: {}\n  ✓ Pane {} — window: {}\n",
                pane.command, pane.pane_id, pane.window_name
            );
            Ok((json!(pane), text))
        }),
        Command::Skill { action } => ("skill", &|| {
            let report = action.run()?;
            Ok((report.json(), report.text()))
        }),
        Command::Language { code } => ("language", &|| language::run(code.as_deref())),
        _ => return None,
    };
    if cli.agent.is_some() {
        return Some(Err(Failure::new(
            "usage",
            format!("{name} does not select a daemon or take --agent"),
        )));
    }
    Some(run())
}

/// Without a subcommand, answer as if `--help` had been requested.
fn parse() -> Result<Cli, clap::Error> {
    Cli::try_parse().or_else(|error| match error.kind() {
        ErrorKind::MissingSubcommand | ErrorKind::DisplayHelpOnMissingArgumentOrSubcommand => {
            Cli::try_parse_from(env::args_os().take(1).chain(["--help".into()]))
        }
        _ => Err(error),
    })
}

fn emit(mut value: Value, ok: bool) {
    value["v"] = json!(1);
    value["ok"] = json!(ok);
    println!("{value}");
}

fn main() -> ExitCode {
    // Internal entry points of this executable. Normal CLI parsing never
    // dispatches these helpers as actions on a user's selected socket.
    let private = match env::args_os().nth(1).as_deref().and_then(|s| s.to_str()) {
        Some("__daemon") => {
            let managed = env::args_os().nth(2).is_some_and(|arg| arg == "--managed");
            Some(daemon::run(managed).map_err(|e| e.to_string()))
        }
        Some("__pty") => std::process::exit(pty::run_helper()),
        Some("__pane") => Some(tmux::pane_main()),
        _ => None,
    };
    if let Some(result) = private {
        return match result {
            Ok(()) => ExitCode::SUCCESS,
            Err(message) => {
                eprintln!("{message}");
                ExitCode::FAILURE
            }
        };
    }
    if env::args_os().len() == 1 && panel::wanted() {
        return panel::run();
    }
    let cli = match parse() {
        Ok(cli) => cli,
        Err(error) => {
            if !env::args_os()
                .skip(1)
                .take_while(|a| a != "--")
                .any(|a| a == "--json")
            {
                error.exit()
            }
            if error.use_stderr() {
                emit(
                    json!({"code":"usage","message":error.to_string().lines().next().unwrap_or("Invalid arguments")}),
                    false,
                );
                return ExitCode::FAILURE;
            }
            emit(json!({"help":error.to_string()}), true);
            return ExitCode::SUCCESS;
        }
    };
    if let Command::McpSetup(options) = &cli.command {
        let result = if cli.agent.is_some() {
            Err("mcp-setup does not select a daemon or take --agent".into())
        } else {
            options.run()
        };
        return match result {
            Ok(value) => {
                if cli.json {
                    emit(value, true);
                } else {
                    println!("{value:#}");
                }
                ExitCode::SUCCESS
            }
            Err(message) => {
                if cli.json {
                    emit(json!(Failure::new("mcp_setup", message)), false);
                } else {
                    eprintln!("MCP setup: {message}");
                }
                ExitCode::FAILURE
            }
        };
    }
    if let Command::Mcp { config } = &cli.command {
        if cli.agent.is_some() || cli.json {
            eprintln!("mcp uses its own stdio protocol and cannot take --agent or --json");
            return ExitCode::FAILURE;
        }
        return match mcp::serve(config) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("MCP: {error}");
                ExitCode::FAILURE
            }
        };
    }
    if let Some(result) = offline(&cli) {
        return match result {
            Ok((value, text)) => {
                if cli.json {
                    emit(value, true);
                } else {
                    println!("{text}");
                }
                ExitCode::SUCCESS
            }
            Err(error) => {
                if cli.json {
                    emit(json!(error), false);
                } else {
                    let multiline = !matches!(cli.command, Command::Skill { .. });
                    println!("\n✗ {}\n", escape_controls(&error.message, multiline));
                }
                ExitCode::FAILURE
            }
        };
    }
    match execute(&cli) {
        Ok(reply) => {
            let (status, code) = reply.status();
            if cli.json {
                let mut value = json!(reply);
                if let Some(code) = code {
                    value[if status == 0 { "warning" } else { "code" }] = json!(code);
                }
                emit(value, status == 0);
            } else {
                reply.display(&cli.command);
            }
            ExitCode::from(status)
        }
        Err(error) => {
            if cli.json {
                emit(json!(error), false);
            } else {
                let prefix = if matches!(cli.command, Command::Run { .. }) {
                    "  "
                } else {
                    "\n"
                };
                println!("{prefix}✗ {}\n", escape_controls(&error.message, true));
                if let Some(id) = error.session_id {
                    println!("  Session ID: {id}\n");
                }
            }
            ExitCode::FAILURE
        }
    }
}
