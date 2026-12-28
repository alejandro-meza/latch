use serde_json::{Value, json};
use std::{
    env,
    fs::{self, DirBuilder, File, Metadata, OpenOptions},
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::{
        ffi::OsStrExt,
        fs::{DirBuilderExt, FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        net::UnixStream,
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Child, Command, ExitStatus, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

const DEFAULT_AGENT: &str = "default";
const SOCKET_MAX: usize = 107;
const PROBE_TIMEOUT: Duration = Duration::from_millis(500);
const START_TIMEOUT: Duration = Duration::from_secs(8);
const STOP_TIMEOUT: Duration = Duration::from_secs(3);
const POLL: Duration = Duration::from_millis(40);

pub enum Target {
    Socket(PathBuf),
    Agent(Agent),
}

pub struct Agent {
    home: PathBuf,
    root: PathBuf,
    runtime: PathBuf,
    socket: PathBuf,
    uid: u32,
}

impl Target {
    pub fn resolve(agent: Option<&str>) -> Result<Self, String> {
        match (agent, env::var_os("LATCH_RS_SOCKET")) {
            (Some(_), Some(_)) => Err("Select either an agent or LATCH_RS_SOCKET".into()),
            (Some(name), None) => Agent::resolve(name).map(Self::Agent),
            (None, Some(socket)) => {
                let path = PathBuf::from(socket);
                if !path.is_absolute() {
                    return Err("Set LATCH_RS_SOCKET to an absolute socket path".into());
                }
                check_socket_length(&path)?;
                Ok(Self::Socket(path))
            }
            (None, None) => Agent::resolve(DEFAULT_AGENT).map(Self::Agent),
        }
    }

    /// A namespace by name, whatever the environment selects.
    pub fn managed(name: &str) -> Result<Self, String> {
        Agent::resolve(name).map(Self::Agent)
    }

    /// Every namespace that has been used, whatever the environment selects.
    pub fn namespaces() -> Result<Vec<(String, Self)>, String> {
        let root = Agent::resolve(DEFAULT_AGENT)?.root;
        let entries = match fs::read_dir(&root) {
            Ok(entries) => entries,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
            Err(error) => return Err(path_error(&root, error)),
        };
        let mut found: Vec<_> = entries
            .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
            .filter_map(|name| {
                let agent = Agent::resolve(&name).ok()?;
                Some((name, Self::Agent(agent)))
            })
            .collect();
        found.sort_by(|(a, _), (b, _)| (a != DEFAULT_AGENT, a).cmp(&(b != DEFAULT_AGENT, b)));
        Ok(found)
    }

    /// Whether the running daemon uses another executable than this client.
    /// `None` when its process is unknown.
    pub fn outdated(&self) -> Option<bool> {
        let Self::Agent(agent) = self else {
            return None;
        };
        let pid = agent.daemon_pid().ok()??;
        // The kernel keeps the link usable after the file is replaced or deleted.
        let theirs = fs::metadata(format!("/proc/{pid}/exe")).ok()?;
        let ours = fs::metadata("/proc/self/exe").ok()?;
        Some((theirs.dev(), theirs.ino()) != (ours.dev(), ours.ino()))
    }

    /// Connect, starting a managed daemon if needed. Return whether this call started it.
    pub fn connect(&self) -> Result<(UnixStream, bool), String> {
        match self {
            Self::Socket(path) => open_socket(path)
                .map(|stream| (stream, false))
                .map_err(|error| socket_error(path, error)),
            Self::Agent(agent) => agent.connect(),
        }
    }

    /// Connect without starting a daemon. `None` means that none is running.
    pub fn open(&self) -> Result<Option<UnixStream>, String> {
        match self {
            Self::Socket(path) => {
                if fs::metadata(path).is_ok_and(|metadata| !metadata.file_type().is_socket()) {
                    return Err(format!("Expected a socket ({})", path.display()));
                }
                open_if_running(path)
            }
            Self::Agent(agent) => agent.open(),
        }
    }

    pub fn doctor(&self) -> Value {
        let (socket, runtime, can_start, agent) = match self {
            Self::Socket(path) => (
                path,
                open_socket(path).ok().and_then(probe_runtime),
                false,
                None,
            ),
            Self::Agent(agent) => {
                let (runtime, can_start) = match agent.open() {
                    Ok(Some(stream)) => (probe_runtime(stream), false),
                    Ok(None) => (None, agent.check_idle().is_ok()),
                    Err(_) => (None, false),
                };
                (&agent.socket, runtime, can_start, Some(agent))
            }
        };
        let tmux = executable_works(agent, "tmux", &["-V"]);
        json!({
            "ready": runtime.is_some() || can_start,
            "daemon": runtime.or(can_start.then_some("rust")),
            "running": runtime.is_some(),
            // Kept for JSON v1. Latch no longer has a Python version to find.
            "python": false,
            "tmux": tmux,
            "socket": socket.to_string_lossy(),
        })
    }

    /// Return whether a daemon was running.
    pub fn stop(&self) -> Result<bool, String> {
        match self {
            Self::Agent(agent) => agent.stop(),
            Self::Socket(_) => Err("Daemon stop requires a managed --agent namespace".into()),
        }
    }
}

impl Agent {
    fn resolve(name: &str) -> Result<Self, String> {
        if !(1..=32).contains(&name.len())
            || !name
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
        {
            return Err(
                "Agent name must contain 1–32 ASCII letters, digits, underscores, or hyphens"
                    .into(),
            );
        }
        let home = env::var_os("HOME")
            .map(PathBuf::from)
            .filter(|path| path.is_absolute())
            .ok_or("Set HOME to an absolute directory for a managed agent")?;
        let home = home
            .canonicalize()
            .map_err(|error| path_error(&home, error))?;
        if !home.is_dir() {
            return Err(format!("HOME must be a directory ({})", home.display()));
        }
        let uid = fs::metadata("/proc/self")
            .map_err(|error| format!("Cannot determine the namespace owner ({error})"))?
            .uid();
        let root = home.join(".latch-rs");
        let runtime = root.join(name);
        let socket = runtime.join(".latch/latch.sock");
        check_socket_length(&socket)?;
        check_socket_length(&runtime.join(format!("tmux-{uid}/latch-drive")))?;
        Ok(Self {
            home,
            root,
            runtime,
            socket,
            uid,
        })
    }

    fn daemon_dir(&self) -> &Path {
        self.socket.parent().expect("agent socket has a parent")
    }

    fn prepare(&self, create: bool) -> Result<(), String> {
        for path in [&*self.root, &*self.runtime, self.daemon_dir()] {
            if create {
                match DirBuilder::new().mode(0o700).create(path) {
                    Ok(()) => fs::set_permissions(path, fs::Permissions::from_mode(0o700))
                        .map_err(|error| path_error(path, error))?,
                    Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (),
                    Err(error) => return Err(path_error(path, error)),
                }
            }
            if let Some(metadata) = metadata(path)?
                && (!metadata.is_dir()
                    || metadata.uid() != self.uid
                    || metadata.mode() & 0o777 != 0o700)
            {
                return Err(format!(
                    "Expected a private directory owned by the current user ({})",
                    path.display()
                ));
            }
        }
        Ok(())
    }

    fn open(&self) -> Result<Option<UnixStream>, String> {
        self.prepare(false)?;
        if let Some(metadata) = metadata(&self.socket)?
            && (!metadata.file_type().is_socket()
                || metadata.uid() != self.uid
                || metadata.nlink() != 1)
        {
            return Err(format!(
                "Expected a private socket owned by the current user ({})",
                self.socket.display()
            ));
        }
        open_if_running(&self.socket)
    }

    fn connect(&self) -> Result<(UnixStream, bool), String> {
        if let Some(stream) = self.open()? {
            return Ok((stream, false));
        }
        self.prepare(true)?;
        let _guard = self.lock()?;
        if let Some(stream) = self.open()? {
            return Ok((stream, false));
        }
        self.check_idle()?;
        self.start().map(|stream| (stream, true))
    }

    fn lock(&self) -> Result<File, String> {
        let path = self.daemon_dir().join(".start.lock");
        let lock = self.open_file(&path)?;
        lock.lock().map_err(|error| path_error(&path, error))?;
        Ok(lock)
    }

    fn open_file(&self, path: &Path) -> Result<File, String> {
        self.check_file(path)?;
        OpenOptions::new()
            .append(true)
            .create(true)
            .mode(0o600)
            .open(path)
            .map_err(|error| path_error(path, error))
    }

    fn check_file(&self, path: &Path) -> Result<bool, String> {
        if let Some(metadata) = metadata(path)? {
            if !metadata.is_file()
                || metadata.uid() != self.uid
                || metadata.nlink() != 1
                || metadata.mode() & 0o777 != 0o600
            {
                return Err(format!(
                    "Expected a private file owned by the current user ({})",
                    path.display()
                ));
            }
            return Ok(true);
        }
        Ok(false)
    }

    fn pending_path(&self) -> PathBuf {
        self.daemon_dir().join(".launch.pid")
    }

    fn live_pid(&self, path: &Path) -> Result<Option<u32>, String> {
        if !self.check_file(path)? {
            return Ok(None);
        }
        let contents = match fs::read_to_string(path) {
            Ok(contents) => contents,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(path_error(path, error)),
        };
        // A previous launcher or daemon could exit between create and write.
        // The daemon lifetime lock still excludes two active servers.
        if contents.is_empty() {
            return Ok(None);
        }
        let pid = contents
            .trim()
            .parse()
            .map_err(|_| format!("Invalid daemon PID in {}", path.display()))?;
        Ok(self.owns_process(pid).then_some(pid))
    }

    fn daemon_pid(&self) -> Result<Option<u32>, String> {
        self.live_pid(&self.daemon_dir().join("latch.pid"))
    }

    fn owns_process(&self, pid: u32) -> bool {
        fs::read_link(format!("/proc/{pid}/cwd")).is_ok_and(|cwd| cwd == self.runtime)
    }

    fn check_idle(&self) -> Result<(), String> {
        if self.daemon_pid()?.is_some() || self.live_pid(&self.pending_path())?.is_some() {
            return Err(format!(
                "Daemon startup is still pending. See {}",
                self.daemon_dir().join("daemon.log").display()
            ));
        }
        Ok(())
    }

    fn command(&self, binary: &std::ffi::OsStr) -> Command {
        let mut command = Command::new(binary);
        command
            .env("HOME", &self.runtime)
            .env("TMUX_TMPDIR", &self.runtime)
            .env("TMPDIR", &self.runtime)
            .env_remove("TMUX")
            .env_remove("TMUX_PANE")
            .env_remove("LATCH_AGENT")
            .env_remove("XDG_CONFIG_HOME");
        command
    }

    fn start(&self) -> Result<UnixStream, String> {
        let log_path = self.daemon_dir().join("daemon.log");
        let exe = env::current_exe().map_err(|e| e.to_string())?;
        if self.check_file(&log_path)? {
            fs::rename(&log_path, self.daemon_dir().join("daemon.log.1"))
                .map_err(|e| path_error(&log_path, e))?;
        }
        let log = self.open_file(&log_path)?;
        let stderr = log
            .try_clone()
            .map_err(|error| path_error(&log_path, error))?;
        // The daemon publishes its own managed PID before binding the socket.
        // Killing this client during startup cannot leave an unmanageable server.
        let mut child = self
            .command(exe.as_os_str())
            .args(["__daemon", "--managed"])
            .current_dir(&self.runtime)
            .process_group(0)
            .stdin(Stdio::null())
            .stdout(log)
            .stderr(stderr)
            .spawn()
            .map_err(|error| {
                format!(
                    "Cannot start Rust daemon ({error}). See {}",
                    log_path.display()
                )
            })?;
        let deadline = Instant::now() + START_TIMEOUT;
        while Instant::now() < deadline {
            if let Some(stream) = self.open()? {
                return Ok(stream);
            }
            if let Some(status) = child
                .try_wait()
                .map_err(|error| path_error(&log_path, error))?
            {
                return Err(format!(
                    "Rust daemon exited ({status}). See {}",
                    log_path.display()
                ));
            }
            thread::sleep(POLL);
        }
        Err(format!(
            "Rust daemon startup timed out. See {}",
            log_path.display()
        ))
    }

    fn stop(&self) -> Result<bool, String> {
        self.prepare(false)?;
        if metadata(self.daemon_dir())?.is_none() {
            return Ok(false);
        }
        let _guard = self.lock()?;
        let Some(stream) = self.open()? else {
            return Ok(false);
        };
        let responding = probe_runtime(stream).is_some();
        let pending_path = self.pending_path();
        let launched = self
            .live_pid(&pending_path)?
            .is_some_and(|pid| self.daemon_pid().is_ok_and(|daemon| daemon == Some(pid)));
        if !responding || !launched {
            return Err(format!(
                "Cannot verify managed daemon at {}",
                self.socket.display()
            ));
        }
        let Some(mut stream) = self.open()? else {
            return Ok(false);
        };
        stream
            .set_write_timeout(Some(PROBE_TIMEOUT))
            .and_then(|()| {
                stream.write_all(br#"{"action":"stop"}"#)?;
                stream.shutdown(Shutdown::Write)
            })
            .map_err(|error| socket_error(&self.socket, error))?;
        let deadline = Instant::now() + STOP_TIMEOUT;
        while Instant::now() < deadline {
            if metadata(&self.socket)?.is_none() && self.daemon_pid()?.is_none() {
                return remove_if_exists(&pending_path).map(|()| true);
            }
            thread::sleep(POLL);
        }
        Err(format!(
            "Daemon stop timed out. See {}",
            self.daemon_dir().join("daemon.log").display()
        ))
    }
}

fn check_socket_length(path: &Path) -> Result<(), String> {
    let bytes = path.as_os_str().as_bytes();
    if bytes.len() > SOCKET_MAX || bytes.contains(&0) {
        return Err(format!(
            "Invalid Unix socket path (maximum {SOCKET_MAX} bytes): {}",
            path.display()
        ));
    }
    Ok(())
}

fn metadata(path: &Path) -> Result<Option<Metadata>, String> {
    match fs::symlink_metadata(path) {
        Ok(metadata) => Ok(Some(metadata)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(path_error(path, error)),
    }
}

fn remove_if_exists(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(path_error(path, error)),
    }
}

fn path_error(path: &Path, error: io::Error) -> String {
    format!("{}: {error}", path.display())
}

fn socket_error(path: &Path, error: io::Error) -> String {
    format!(
        "Daemon connection failed at {} ({error}). See daemon.log",
        path.display()
    )
}

// A Unix listener with a full backlog can block connect until it accepts a client.
fn bounded<T: Send + 'static>(
    work: impl FnOnce() -> io::Result<T> + Send + 'static,
) -> io::Result<T> {
    let (sender, receiver) = mpsc::sync_channel(1);
    thread::Builder::new().spawn(move || {
        let _ = sender.send(work());
    })?;
    receiver
        .recv_timeout(PROBE_TIMEOUT)
        .map_err(|error| io::Error::new(io::ErrorKind::TimedOut, error))?
}

fn open_socket(path: &Path) -> io::Result<UnixStream> {
    let path = path.to_path_buf();
    bounded(move || UnixStream::connect(path))
}

fn open_if_running(path: &Path) -> Result<Option<UnixStream>, String> {
    match open_socket(path) {
        Ok(stream) => Ok(Some(stream)),
        Err(error)
            if matches!(
                error.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused
            ) =>
        {
            Ok(None)
        }
        Err(error) => Err(socket_error(path, error)),
    }
}

pub fn probe_runtime(mut stream: UnixStream) -> Option<&'static str> {
    bounded(move || {
        stream.set_read_timeout(Some(PROBE_TIMEOUT))?;
        stream.set_write_timeout(Some(PROBE_TIMEOUT))?;
        stream.write_all(br#"{"action":"ping","details":true}"#)?;
        stream.shutdown(Shutdown::Write)?;
        let response = serde_json::from_reader::<_, Value>(stream.take(4096))?;
        Ok(
            (response["pong"] == true).then_some(if response["daemon"] == "rust" {
                "rust"
            } else {
                "python"
            }),
        )
    })
    .ok()
    .flatten()
}

fn executable_works(agent: Option<&Agent>, executable: &str, args: &[&str]) -> bool {
    let mut command = match agent {
        Some(agent) => {
            let mut command = agent.command(executable.as_ref());
            command.current_dir(&agent.home);
            command
        }
        None => Command::new(executable),
    };
    command
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok_and(|mut child| wait_for_probe(&mut child).is_some_and(|status| status.success()))
}

fn wait_for_probe(child: &mut Child) -> Option<ExitStatus> {
    let deadline = Instant::now() + PROBE_TIMEOUT;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) => thread::sleep(POLL),
            Err(_) => break,
        }
    }
    let _ = child.kill();
    let _ = child.wait();
    None
}
