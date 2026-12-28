use crate::session::{LaunchEnv, apply_umask};
use std::ffi::{CString, OsStr};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsFd;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use nix::errno::Errno;
use nix::fcntl::OFlag;
use nix::poll::{PollFd, PollFlags, PollTimeout, poll};
use nix::pty::{PtyMaster, grantpt, posix_openpt, ptsname_r, unlockpt};
use nix::sys::signal::{Signal, killpg};
use nix::sys::termios::{LocalFlags, SetArg, tcgetattr, tcsetattr};
use nix::sys::wait::{Id, WaitPidFlag, WaitStatus, waitid};
use nix::unistd::{
    AccessFlags, Pid, access, dup2_stderr, dup2_stdin, dup2_stdout, execve, setsid, tcgetpgrp,
};

const CHUNK_SIZE: usize = 8192;
const MCP_BUFFER_LIMIT: usize = 64 * 1024;
const SEND_TIMEOUT: Duration = Duration::from_millis(100);

pub struct Pty {
    master: Option<PtyMaster>,
    child: Option<Child>,
    buffered: Vec<u8>,
    buffer_limit: Option<usize>,
    incomplete_utf8: Vec<u8>,
}

impl Pty {
    pub fn start(command: &str, cwd: &Path, env: &LaunchEnv) -> Result<Self, String> {
        Self::start_with_buffer_limit(&split_command(command), cwd, env, None)
    }

    pub fn start_argv(args: &[String], cwd: &Path, env: &LaunchEnv) -> Result<Self, String> {
        Self::start_with_buffer_limit(args, cwd, env, Some(MCP_BUFFER_LIMIT))
    }

    fn start_with_buffer_limit(
        args: &[String],
        cwd: &Path,
        env: &LaunchEnv,
        buffer_limit: Option<usize>,
    ) -> Result<Self, String> {
        if args.first().is_none_or(String::is_empty) {
            return Err("The command was not found or was not executable".into());
        }
        let master =
            posix_openpt(OFlag::O_RDWR | OFlag::O_NOCTTY | OFlag::O_CLOEXEC | OFlag::O_NONBLOCK)
                .map_err(|err| format!("could not open PTY master: {err}"))?;
        grantpt(&master).map_err(|err| format!("could not grant PTY access: {err}"))?;
        unlockpt(&master).map_err(|err| format!("could not unlock PTY: {err}"))?;
        let slave = ptsname_r(&master).map_err(|err| format!("could not find PTY slave: {err}"))?;
        let helper = std::env::current_exe().map_err(|err| err.to_string())?;
        let environment = serde_json::to_vec(env).map_err(|err| err.to_string())?;
        let child = Command::new(helper)
            .arg("__pty")
            .arg(slave)
            .args(args)
            .current_dir(cwd)
            .env_clear()
            .stdin(Stdio::piped())
            // The system loader can write warnings to stderr before main.
            // Reserve stdout for the helper's close-on-exec status channel.
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|err| format!("could not start PTY in {}: {err}", cwd.display()))?;

        let mut session = Self {
            master: Some(master),
            child: Some(child),
            buffered: Vec::new(),
            buffer_limit,
            incomplete_utf8: Vec::new(),
        };
        let child = session.child.as_mut().ok_or("missing PTY child")?;
        let sent = child
            .stdin
            .take()
            .ok_or("missing PTY startup input")?
            .write_all(&environment);
        let mut startup_status = String::new();
        child
            .stdout
            .take()
            .ok_or("missing PTY startup status")?
            .read_to_string(&mut startup_status)
            .map_err(|err| format!("could not read PTY startup status: {err}"))?;
        match startup_status.as_str() {
            "exec\n" => (),
            "" => return Err("PTY helper exited before reporting status".into()),
            message => return Err(message.trim_start_matches("exec\n").trim_end().to_owned()),
        }
        sent.map_err(|err| format!("could not send PTY environment: {err}"))?;
        Ok(session)
    }

    pub fn send(&mut self, text: &str) -> Result<(), String> {
        let master = self.master.as_ref().ok_or("PTY is closed")?;
        let start = Instant::now();
        let mut bytes = text.as_bytes();
        while !bytes.is_empty() {
            match nix::unistd::write(master, bytes) {
                Ok(count) if count > 0 => bytes = &bytes[count..],
                Err(Errno::EINTR) => continue,
                Ok(_) | Err(Errno::EAGAIN) => {
                    let remaining = SEND_TIMEOUT.saturating_sub(start.elapsed());
                    let read_size = self.buffer_read_size();
                    let mut events = PollFlags::POLLOUT;
                    if read_size > 0 {
                        events |= PollFlags::POLLIN;
                    }
                    let ready = if remaining.is_zero() {
                        PollFlags::empty()
                    } else {
                        poll_master(master, events, remaining)?
                    };
                    if ready.contains(PollFlags::POLLIN) {
                        // A program writing before it reads can fill both directions of the PTY.
                        let mut chunk = [0; CHUNK_SIZE];
                        if let Ok(count) = nix::unistd::read(master, &mut chunk[..read_size]) {
                            self.buffered.extend_from_slice(&chunk[..count]);
                        }
                    }
                    if ready.is_empty() || ready.intersects(PollFlags::POLLHUP | PollFlags::POLLERR)
                    {
                        let written = text.len() - bytes.len();
                        return Err(format!(
                            "PTY stopped accepting input after {written} of {} bytes",
                            text.len()
                        ));
                    }
                }
                Err(err) => return Err(format!("could not send PTY input: {err}")),
            }
        }
        Ok(())
    }

    pub fn read(&mut self, timeout: Duration) -> Result<(String, bool), String> {
        if !self.buffered.is_empty() {
            let buffered = std::mem::take(&mut self.buffered);
            return Ok((self.decode(&buffered, false), false));
        }
        let Some(master) = &self.master else {
            return Ok((self.decode(&[], true), true));
        };
        let start = Instant::now();
        let mut chunk = [0; CHUNK_SIZE];
        loop {
            match nix::unistd::read(master, &mut chunk) {
                Ok(0) | Err(Errno::EIO) => {
                    self.master = None;
                    return Ok((self.decode(&[], true), true));
                }
                Ok(count) => return Ok((self.decode(&chunk[..count], false), false)),
                Err(Errno::EINTR) => continue,
                Err(Errno::EAGAIN) => {
                    let remaining = timeout.saturating_sub(start.elapsed());
                    if remaining.is_zero()
                        || poll_master(master, PollFlags::POLLIN, remaining)?.is_empty()
                    {
                        return Ok((String::new(), false));
                    }
                }
                Err(err) => return Err(format!("could not read PTY output: {err}")),
            }
        }
    }

    pub fn alive(&mut self) -> bool {
        if let Some(child) = &self.child {
            let pid = Pid::from_raw(child.id() as i32);
            // Leave the PID reserved until we have signaled the process group.
            match waitid(
                Id::Pid(pid),
                WaitPidFlag::WEXITED | WaitPidFlag::WNOHANG | WaitPidFlag::WNOWAIT,
            ) {
                Ok(WaitStatus::Exited(..) | WaitStatus::Signaled(..)) => self.stop_child(),
                Err(Errno::ECHILD) => self.child = None,
                _ => return true,
            }
        }
        self.buffer_hung_up_output();
        false
    }

    fn buffer_read_size(&self) -> usize {
        self.buffer_limit.map_or(CHUNK_SIZE, |limit| {
            limit.saturating_sub(self.buffered.len()).min(CHUNK_SIZE)
        })
    }

    fn buffer_hung_up_output(&mut self) {
        let Some(master) = &self.master else {
            return;
        };
        // Keep the descriptor open when some output still needs to be read.
        if !poll_master(master, PollFlags::POLLIN, Duration::ZERO)
            .is_ok_and(|flags| flags.contains(PollFlags::POLLHUP))
        {
            return;
        }
        let mut chunk = [0; CHUNK_SIZE];
        loop {
            let read_size = self.buffer_read_size();
            if read_size == 0 {
                return;
            }
            match nix::unistd::read(master, &mut chunk[..read_size]) {
                Ok(0) | Err(Errno::EIO) => {
                    self.master = None;
                    return;
                }
                Ok(count) => self.buffered.extend_from_slice(&chunk[..count]),
                Err(Errno::EINTR) => continue,
                Err(_) => return,
            }
        }
    }

    pub fn kill(&mut self) {
        self.stop_child();
        self.master = None;
    }

    fn stop_child(&mut self) {
        if let Some(mut child) = self.child.take() {
            let pid = Pid::from_raw(child.id() as i32);
            if let Some(master) = &self.master
                && let Ok(foreground) = tcgetpgrp(master)
                && foreground.as_raw() > 0
                && foreground != pid
            {
                let _ = killpg(foreground, Signal::SIGKILL);
            }
            let _ = killpg(pid, Signal::SIGKILL);
            // Also covers a helper that failed before creating its own process group.
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    fn decode(&mut self, new_bytes: &[u8], eof: bool) -> String {
        let mut bytes = std::mem::take(&mut self.incomplete_utf8);
        bytes.extend_from_slice(new_bytes);
        let mut remaining = bytes.as_slice();
        let mut text = String::new();
        loop {
            match std::str::from_utf8(remaining) {
                Ok(valid) => {
                    text.push_str(valid);
                    return text;
                }
                Err(err) => {
                    let (valid, rest) = remaining.split_at(err.valid_up_to());
                    text.push_str(&String::from_utf8_lossy(valid));
                    if let Some(invalid_length) = err.error_len() {
                        text.push('\u{fffd}');
                        remaining = &rest[invalid_length..];
                    } else {
                        if eof {
                            text.push('\u{fffd}');
                        } else {
                            self.incomplete_utf8.extend_from_slice(rest);
                        }
                        return text;
                    }
                }
            }
        }
    }
}

impl Drop for Pty {
    fn drop(&mut self) {
        self.kill();
    }
}

fn poll_master(
    master: &PtyMaster,
    events: PollFlags,
    timeout: Duration,
) -> Result<PollFlags, String> {
    let start = Instant::now();
    let mut fds = [PollFd::new(master.as_fd(), events)];
    loop {
        let remaining = timeout.saturating_sub(start.elapsed());
        let millis = remaining.as_nanos().div_ceil(1_000_000);
        let poll_timeout = PollTimeout::try_from(millis).unwrap_or(PollTimeout::MAX);
        match poll(&mut fds, poll_timeout) {
            Ok(_) => return Ok(fds[0].revents().unwrap_or_else(PollFlags::empty)),
            Err(Errno::EINTR) if !remaining.is_zero() => continue,
            Err(Errno::EINTR) => return Ok(PollFlags::empty()),
            Err(err) => return Err(format!("could not poll PTY: {err}")),
        }
    }
}

// Match pexpect's argument splitting, including literal backslashes inside quotes.
fn split_command(command: &str) -> Vec<String> {
    let mut args = Vec::new();
    let mut word = String::new();
    let mut chars = command.chars();
    let mut quote = None;
    let mut in_word = true;
    while let Some(ch) = chars.next() {
        match quote {
            Some(end) if ch == end => quote = None,
            Some(_) => word.push(ch),
            None => match ch {
                '\'' | '"' => {
                    quote = Some(ch);
                    in_word = true;
                }
                '\\' => {
                    if let Some(escaped) = chars.next() {
                        word.push(escaped);
                        in_word = true;
                    }
                }
                ch if ch.is_whitespace() => {
                    if in_word {
                        args.push(std::mem::take(&mut word));
                        in_word = false;
                    }
                }
                _ => {
                    word.push(ch);
                    in_word = true;
                }
            },
        }
    }
    if !word.is_empty() {
        args.push(word);
    }
    args
}

pub fn run_helper() -> i32 {
    // Keep a close-on-exec copy while attaching the slave to stdout. The
    // parent sees EOF before any output from the requested program.
    let Ok(status_fd) = io::stdout().as_fd().try_clone_to_owned() else {
        return 1;
    };
    let mut status = File::from(status_fd);
    let Err(error) = setup_and_exec(&mut status);
    let _ = writeln!(status, "{error}");
    1
}

fn setup_and_exec(status: &mut File) -> Result<std::convert::Infallible, String> {
    let mut args = std::env::args_os().skip(2);
    let slave = args.next().ok_or("missing PTY slave path")?;
    let program = args.next().ok_or("missing PTY program")?;
    let mut env: LaunchEnv = serde_json::from_reader(io::stdin().lock())
        .map_err(|err| format!("could not read PTY environment: {err}"))?;
    let path = find_executable(&program, env.vars.get("PATH").map(String::as_str))?;
    env.vars.remove("PWD");
    let mut environment = env
        .vars
        .into_iter()
        .map(|(key, value)| {
            if key.is_empty() || key.contains('=') {
                return Err("invalid PTY environment key".to_owned());
            }
            CString::new(format!("{key}={value}")).map_err(|_| "NUL in PTY environment".to_owned())
        })
        .collect::<Result<Vec<_>, _>>()?;
    let cwd =
        std::env::current_dir().map_err(|err| format!("could not read PTY directory: {err}"))?;
    let mut pwd = b"PWD=".to_vec();
    pwd.extend_from_slice(cwd.as_os_str().as_bytes());
    environment.push(CString::new(pwd).map_err(|_| "NUL in PTY directory")?);
    let argv = std::iter::once(path.as_os_str().to_owned())
        .chain(args)
        .map(|arg| CString::new(arg.as_bytes()).map_err(|_| "NUL in PTY command"))
        .collect::<Result<Vec<_>, _>>()?;

    setsid().map_err(|err| format!("could not start PTY session: {err}"))?;
    // A session leader opening the slave without O_NOCTTY acquires it as its controlling terminal.
    let tty = OpenOptions::new()
        .read(true)
        .write(true)
        .open(slave)
        .map_err(|err| format!("could not open PTY slave: {err}"))?;
    let mut attributes =
        tcgetattr(&tty).map_err(|err| format!("could not read PTY settings: {err}"))?;
    attributes.local_flags.remove(LocalFlags::ECHO);
    tcsetattr(&tty, SetArg::TCSANOW, &attributes)
        .map_err(|err| format!("could not disable PTY echo: {err}"))?;
    rustix::termios::tcsetwinsize(
        &tty,
        rustix::termios::Winsize {
            ws_row: 24,
            ws_col: 80,
            ws_xpixel: 0,
            ws_ypixel: 0,
        },
    )
    .map_err(|err| format!("could not set PTY dimensions: {err}"))?;
    dup2_stdin(&tty)
        .and_then(|()| dup2_stdout(&tty))
        .and_then(|()| dup2_stderr(&tty))
        .map_err(|err| format!("could not attach PTY to standard descriptors: {err}"))?;
    writeln!(status, "exec").map_err(|err| format!("could not report PTY startup: {err}"))?;
    apply_umask(env.umask);
    execve(&argv[0], &argv, &environment)
        .map_err(|err| format!("could not execute {}: {err}", path.display()))
}

fn find_executable(program: &OsStr, path: Option<&str>) -> Result<PathBuf, String> {
    let is_executable =
        |candidate: &Path| candidate.is_file() && access(candidate, AccessFlags::X_OK).is_ok();
    let found = if program.as_bytes().contains(&b'/') {
        let candidate = PathBuf::from(program);
        is_executable(&candidate).then_some(candidate)
    } else {
        let path = path
            .filter(|path| !path.is_empty())
            .unwrap_or("/bin:/usr/bin");
        std::env::split_paths(path)
            .map(|directory| directory.join(program))
            .find(|candidate| is_executable(candidate))
    };
    found.ok_or_else(|| {
        format!(
            "The command was not found or was not executable: {}.",
            program.to_string_lossy()
        )
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::OpenOptionsExt;

    fn bounded_pty_with_pending_output() -> (Pty, File) {
        let master = posix_openpt(OFlag::O_RDWR | OFlag::O_NOCTTY | OFlag::O_NONBLOCK).unwrap();
        grantpt(&master).unwrap();
        unlockpt(&master).unwrap();
        let mut slave = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(OFlag::O_NOCTTY.bits())
            .open(ptsname_r(&master).unwrap())
            .unwrap();
        let mut attributes = tcgetattr(&slave).unwrap();
        nix::sys::termios::cfmakeraw(&mut attributes);
        tcsetattr(&slave, SetArg::TCSANOW, &attributes).unwrap();
        slave.write_all(b"abcd").unwrap();
        let pty = Pty {
            master: Some(master),
            child: None,
            buffered: vec![b'x'; MCP_BUFFER_LIMIT - 2],
            buffer_limit: Some(MCP_BUFFER_LIMIT),
            incomplete_utf8: Vec::new(),
        };
        (pty, slave)
    }

    #[test]
    fn quoted_arguments_preserve_terminal_escapes() {
        assert_eq!(
            split_command(r#"sh -c 'printf "\033[32mhi"' "#),
            ["sh", "-c", r#"printf "\033[32mhi""#]
        );
        assert_eq!(
            split_command(r"printf hello\ world #"),
            ["printf", "hello world", "#"]
        );
    }

    #[test]
    fn decoder_keeps_partial_characters_until_eof() {
        let mut pty = Pty {
            master: None,
            child: None,
            buffered: Vec::new(),
            buffer_limit: None,
            incomplete_utf8: Vec::new(),
        };
        assert_eq!(pty.decode(&[b'x', 0xc3], false), "x");
        assert_eq!(pty.decode(&[0xb1, 0xe2], false), "ñ");
        assert_eq!(pty.decode(&[], true), "\u{fffd}");
    }

    #[test]
    fn blocked_send_leaves_output_in_the_pty_when_the_buffer_fills() {
        let (mut pty, _slave) = bounded_pty_with_pending_output();

        let err = pty.send(&"i".repeat(128 * 1024)).unwrap_err();
        assert!(err.starts_with("PTY stopped accepting input after "));
        assert_eq!(pty.buffered.len(), MCP_BUFFER_LIMIT);
        assert!(pty.read(SEND_TIMEOUT).unwrap().0.ends_with("ab"));
        assert_eq!(pty.read(SEND_TIMEOUT).unwrap(), ("cd".into(), false));
    }

    #[test]
    fn hangup_preserves_output_in_order_after_the_buffer_fills() {
        let (mut pty, slave) = bounded_pty_with_pending_output();
        drop(slave);

        assert!(!pty.alive());
        assert!(!pty.alive());
        assert_eq!(pty.buffered.len(), MCP_BUFFER_LIMIT);
        assert!(pty.read(SEND_TIMEOUT).unwrap().0.ends_with("ab"));
        assert_eq!(pty.read(SEND_TIMEOUT).unwrap(), ("cd".into(), false));
        assert_eq!(pty.read(SEND_TIMEOUT).unwrap(), (String::new(), true));
        assert!(pty.master.is_none());
    }
}
