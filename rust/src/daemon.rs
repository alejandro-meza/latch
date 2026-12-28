//! Private Linux daemon. The caller creates the runtime directory before launch.
use crate::{
    session::{LaunchEnv, Session},
    tmux,
};
use fancy_regex::Regex;
use nix::{
    poll::{PollFd, PollFlags, poll},
    sys::socket::{getsockopt, sockopt::PeerCredentials},
    unistd::Uid,
};
use serde::Deserialize;
use serde_json::{Value, json};
use signal_hook::{
    consts::{SIGHUP, SIGINT, SIGTERM},
    flag,
};
use std::{
    collections::BTreeMap,
    env,
    fs::{self, File, OpenOptions, Permissions},
    io::{self, Read, Write},
    os::{
        fd::AsFd,
        unix::{
            fs::{FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt},
            net::{UnixListener, UnixStream},
        },
    },
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    thread,
    time::{Duration, Instant},
};

const SOCKET: &str = ".latch/latch.sock";
const PID: &str = ".latch/latch.pid";
const MAX_REQUEST: u64 = 8 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
enum Request {
    Ping {
        #[serde(default)]
        details: bool,
    },
    List,
    Stop,
    New {
        command: String,
        backend: Option<String>,
        cwd: Option<PathBuf>,
        env: Option<BTreeMap<String, String>>,
        pattern: Option<String>,
        umask: Option<u32>,
    },
    Send {
        session_id: String,
        keys: String,
    },
    Sendline {
        session_id: String,
        #[serde(default)]
        line: String,
    },
    Output {
        session_id: String,
        #[serde(default)]
        strip_ansi: bool,
    },
    Screen {
        session_id: String,
    },
    Attach {
        session_id: String,
    },
    WaitFor {
        session_id: String,
        pattern: String,
        timeout: Option<f64>,
        #[serde(default)]
        strip_ansi: bool,
    },
    Alive {
        session_id: String,
    },
    Kill {
        session_id: String,
    },
}

type Response = Result<Value, Value>;
fn error(message: impl AsRef<str>) -> Value {
    json!({"error":message.as_ref()})
}
fn missing(id: &str) -> Value {
    json!({"error":format!("Session '{id}' not found"),"code":"not_found"})
}
fn compile(pattern: &str) -> Result<Regex, Value> {
    Regex::new(pattern)
        .map_err(|e| json!({"error":format!("Invalid regex: {e}"),"code":"invalid_pattern"}))
}

#[derive(Default)]
struct Server {
    sessions: Mutex<Vec<Arc<Session>>>,
    // Serialize new pane/server initialization without blocking existing sessions.
    creating: Mutex<()>,
    stopping: AtomicBool,
}

impl Server {
    fn get(&self, id: &str) -> Result<Arc<Session>, Value> {
        self.sessions
            .lock()
            .unwrap()
            .iter()
            .find(|s| s.id == id)
            .cloned()
            .ok_or_else(|| missing(id))
    }

    fn dispatch(&self, request: Request, pid: i32) -> Response {
        use Request::*;
        match request {
            Ping { details: true } => Ok(json!({"pong":true,"daemon":"rust"})),
            Ping { details: false } => Ok(json!({"pong":true})),
            Stop => {
                eprintln!("stop requested by pid={pid}");
                self.stopping.store(true, Ordering::Release);
                Ok(json!({"ok":true}))
            }
            List => {
                let snapshot = self.sessions.lock().unwrap().clone();
                let rows: Vec<_> = snapshot.iter().filter_map(|s| s.describe()).collect();
                Ok(json!({"sessions":rows}))
            }
            New {
                command,
                backend,
                cwd,
                env,
                pattern,
                umask,
            } => {
                if let Some(pattern) = pattern {
                    compile(&pattern)?;
                }
                if umask.is_some_and(|mask| mask > 0o777) {
                    return Err(error("Invalid umask"));
                }
                let _guard = self.creating.lock().unwrap();
                if self.stopping.load(Ordering::Acquire) {
                    return Err(error("Daemon stopping"));
                }
                let id = loop {
                    let mut bytes = [0u8; 4];
                    getrandom::fill(&mut bytes).map_err(|_| error("Cannot allocate session ID"))?;
                    let id = format!("{:08x}", u32::from_ne_bytes(bytes));
                    if self.get(&id).is_err() {
                        break id;
                    }
                };
                let cwd = cwd.unwrap_or_else(|| PathBuf::from("."));
                let cwd = std::path::absolute(cwd).map_err(|_| error("Invalid directory"))?;
                let env = match env {
                    Some(vars) => vars,
                    None => env::vars_os()
                        .map(|(key, value)| {
                            Ok((
                                key.into_string()
                                    .map_err(|_| error("Non-UTF-8 environment key"))?,
                                value
                                    .into_string()
                                    .map_err(|_| error("Non-UTF-8 environment value"))?,
                            ))
                        })
                        .collect::<Result<_, Value>>()?,
                };
                if env
                    .iter()
                    .any(|(k, v)| k.is_empty() || k.contains(['=', '\0']) || v.contains('\0'))
                {
                    return Err(error("Invalid environment"));
                }
                let s = Session::start(
                    id.clone(),
                    command,
                    backend.as_deref().unwrap_or("pty"),
                    &cwd,
                    &LaunchEnv { vars: env, umask },
                )
                .map_err(error)?;
                self.sessions.lock().unwrap().push(Arc::new(s));
                Ok(json!({"session_id":id}))
            }
            Alive { session_id } => Ok(json!({"alive":self.get(&session_id)?.alive()})),
            Kill { session_id } => {
                let s = {
                    let mut sessions = self.sessions.lock().unwrap();
                    let index = sessions
                        .iter()
                        .position(|s| s.id == session_id)
                        .ok_or_else(|| missing(&session_id))?;
                    sessions.remove(index)
                };
                s.kill(false);
                Ok(json!({"ok":true}))
            }
            Send { session_id, keys } => {
                self.get(&session_id)?.send(&keys).map_err(error)?;
                Ok(json!({"ok":true}))
            }
            Sendline {
                session_id,
                mut line,
            } => {
                line.push('\n');
                self.get(&session_id)?.send(&line).map_err(error)?;
                Ok(json!({"ok":true}))
            }
            Output {
                session_id,
                strip_ansi,
            } => self.get(&session_id)?.output(strip_ansi).map_err(error),
            Screen { session_id } => match self.get(&session_id)?.screen().map_err(error)? {
                Some(screen) => Ok(json!({"output":screen})),
                None => Err(json!({
                    "error":"The current screen is only available in sessions started with --tmux",
                    "code":"unsupported",
                })),
            },
            Attach { session_id } => {
                match self.get(&session_id)?.prepare_attach().map_err(error)? {
                    Some((socket, session)) => Ok(json!({"socket":socket,"session":session})),
                    None => Err(json!({
                        "error":"Only sessions started with --tmux can be attached",
                        "code":"unsupported",
                    })),
                }
            }
            WaitFor {
                session_id,
                pattern,
                timeout,
                strip_ansi,
            } => {
                let compiled = compile(&pattern)?;
                let seconds = timeout.unwrap_or(10.0);
                if !(0.0..=u32::MAX as f64).contains(&seconds) {
                    return Err(error("Invalid timeout"));
                }
                self.get(&session_id)?
                    .wait(compiled, Duration::from_secs_f64(seconds), strip_ansi)
                    .map_err(error)
            }
        }
    }

    fn handle(&self, mut stream: UnixStream) -> io::Result<()> {
        let peer = getsockopt(&stream, PeerCredentials)?;
        if peer.uid() != Uid::current().as_raw() {
            return Ok(());
        }
        stream.set_read_timeout(Some(Duration::from_secs(10)))?;
        stream.set_write_timeout(Some(Duration::from_secs(10)))?;
        let mut data = Vec::new();
        (&stream).take(MAX_REQUEST + 1).read_to_end(&mut data)?;
        if data.is_empty() {
            return Ok(());
        } // A probe connects and closes.
        let reply = if data.len() as u64 > MAX_REQUEST {
            error("Request too large")
        } else if let Ok(request) = serde_json::from_slice(&data) {
            self.dispatch(request, peer.pid()).unwrap_or_else(|err| err)
        } else {
            error("Invalid RPC request")
        };
        if reply.get("error").is_some() {
            eprintln!("request failed for pid={}", peer.pid());
        }
        stream.write_all(reply.to_string().as_bytes())
    }
}

// Drop the endpoint while still holding the lifetime lock.
struct Endpoint {
    listener: UnixListener,
    _lock: File,
}

impl Drop for Endpoint {
    fn drop(&mut self) {
        let _ = fs::remove_file(SOCKET);
        let _ = fs::remove_file(PID);
    }
}

fn private_file(path: &str) -> io::Result<File> {
    OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(nix::libc::O_NOFOLLOW)
        .open(path)
}

fn write_pid(path: &str) -> io::Result<()> {
    if let Ok(meta) = fs::symlink_metadata(path)
        && (!meta.is_file() || meta.nlink() != 1 || meta.uid() != Uid::current().as_raw())
    {
        return Err(io::Error::other("Expected a private PID file"));
    }
    let mut pid = private_file(path)?;
    pid.set_permissions(Permissions::from_mode(0o600))?;
    pid.set_len(0)?;
    writeln!(pid, "{}", std::process::id())?;
    Ok(())
}

fn listen(managed: bool) -> io::Result<Endpoint> {
    let cwd = env::current_dir()?;
    for key in ["HOME", "TMUX_TMPDIR", "TMPDIR"] {
        if env::var_os(key).as_deref() != Some(cwd.as_os_str()) {
            return Err(io::Error::other("Expected a private agent directory"));
        }
    }
    for path in [Path::new("."), Path::new(".latch")] {
        let meta = fs::symlink_metadata(path)?;
        if !meta.is_dir() || meta.uid() != Uid::current().as_raw() || meta.mode() & 0o777 != 0o700 {
            return Err(io::Error::other("Expected private runtime permissions"));
        }
    }
    let lock = private_file(".latch/.daemon.lock")?;
    lock.try_lock()
        .map_err(|_| io::Error::other("Daemon already running"))?;
    if let Ok(meta) = fs::symlink_metadata(SOCKET) {
        if !meta.file_type().is_socket()
            || !matches!(UnixStream::connect(SOCKET),Err(e) if e.kind()==io::ErrorKind::ConnectionRefused)
        {
            return Err(io::Error::other("Socket already in use"));
        }
        fs::remove_file(SOCKET)?;
    }
    write_pid(PID)?;
    if managed {
        write_pid(".latch/.launch.pid")?;
    }
    let endpoint = Endpoint {
        listener: UnixListener::bind(SOCKET)?,
        _lock: lock,
    };
    fs::set_permissions(SOCKET, Permissions::from_mode(0o600))?;
    endpoint.listener.set_nonblocking(true)?;
    Ok(endpoint)
}

pub fn run(managed: bool) -> io::Result<()> {
    // A daemon spawns helpers from its own release even after a client upgrade.
    // The installer requires an exclusive flock before removing this file.
    let executable = File::open(env::current_exe()?)?;
    executable
        .try_lock_shared()
        .map_err(|_| io::Error::other("Release is being removed"))?;
    let signal = Arc::new(AtomicUsize::new(0));
    for sig in [SIGTERM, SIGINT, SIGHUP] {
        flag::register_usize(sig, signal.clone(), sig as usize)?;
    }
    let endpoint = listen(managed)?;
    let server = Arc::new(Server::default());
    let adopted: Vec<_> = tmux::adopt()
        .into_iter()
        .map(Session::adopt)
        .map(Arc::new)
        .collect();
    eprintln!(
        "Rust daemon started pid={} version={} adopted={}",
        std::process::id(),
        env!("CARGO_PKG_VERSION"),
        adopted.len()
    );
    *server.sessions.lock().unwrap() = adopted;
    let mut last_reap = Instant::now();
    let mut pollfds = [PollFd::new(endpoint.listener.as_fd(), PollFlags::POLLIN)];
    while !server.stopping.load(Ordering::Acquire) && signal.load(Ordering::Relaxed) == 0 {
        if last_reap.elapsed() >= Duration::from_secs(1) {
            for session in server.sessions.lock().unwrap().clone() {
                session.reap();
            }
            last_reap = Instant::now();
        }
        match poll(&mut pollfds, 40u16) {
            Ok(0) | Err(nix::errno::Errno::EINTR) => continue,
            Err(e) => return Err(e.into()),
            _ => (),
        }
        let stream = match endpoint.listener.accept() {
            Ok((stream, _)) => stream,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
            Err(e) => return Err(e),
        };
        let worker = server.clone();
        if thread::Builder::new()
            .spawn(move || {
                if worker.handle(stream).is_err() {
                    eprintln!("client connection closed");
                }
            })
            .is_err()
        {
            eprintln!("cannot start worker");
        }
    }
    let preserve_panes = !server.stopping.swap(true, Ordering::AcqRel);
    eprintln!(
        "Rust daemon shutting down signal={}",
        signal.load(Ordering::Relaxed)
    );
    let _guard = server.creating.lock().unwrap();
    let sessions = std::mem::take(&mut *server.sessions.lock().unwrap());
    for s in sessions {
        s.kill(preserve_panes);
    }
    if !preserve_panes {
        tmux::stop_server();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_an_umask_outside_the_permission_bits() {
        let request = serde_json::from_value(json!({
            "action": "new", "command": "cat", "backend": "invalid", "umask": 0o1000,
        }))
        .unwrap();
        let rejected = Server::default().dispatch(request, 0).unwrap_err();
        assert_eq!(rejected["error"], "Invalid umask");
    }

    #[test]
    fn validates_pattern_before_creating_or_looking_up_a_session() {
        let server = Server::default();
        let bad = server
            .dispatch(
                Request::WaitFor {
                    session_id: "missing".into(),
                    pattern: "[".into(),
                    timeout: None,
                    strip_ansi: false,
                },
                0,
            )
            .unwrap_err();
        assert_eq!(bad["code"], "invalid_pattern");
        assert_eq!(
            server.dispatch(Request::List, 0).unwrap(),
            json!({"sessions":[]})
        );
    }
}
