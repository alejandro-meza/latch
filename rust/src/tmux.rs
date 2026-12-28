use crate::session::{LaunchEnv, apply_umask};
use std::collections::BTreeMap;
use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::{self, DirBuilder, OpenOptions, Permissions};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

pub(crate) const TMUX_LABEL: &str = "latch-drive";
const COMMAND_OPTION: &str = "@latch-command-hex";
const PANE_OPTION: &str = "@latch-pane-id";
// Leave room for tmux's command framing and other arguments.
const MAX_LITERAL_BYTES: usize = 8192;
const KEY_TABLE: &str = "latch";
const PANE_ENV: [&str; 3] = ["TERM", "TMUX", "TMUX_PANE"];
// What tmux itself needs, besides LC_*. Programs get their environment from a file.
const TMUX_ENV: [&str; 9] = [
    "HOME",
    "PATH",
    "SHELL",
    "USER",
    "LOGNAME",
    "TERM",
    "LANG",
    "TMPDIR",
    "TMUX_TMPDIR",
];
const KEY_MAP: [(&str, &str); 12] = [
    ("\x1b[A", "Up"),
    ("\x1b[B", "Down"),
    ("\x1b[C", "Right"),
    ("\x1b[D", "Left"),
    ("\r", "Enter"),
    ("\n", "Enter"),
    ("\t", "Tab"),
    ("\x1b", "Escape"),
    ("\x03", "C-c"),
    ("\x04", "C-d"),
    ("\x7f", "BSpace"),
    ("\x08", "BSpace"),
];

pub struct Tmux {
    session_name: String,
    pane_id: String,
}

impl Tmux {
    pub fn start(id: &str, command: &str, cwd: &Path, env: &LaunchEnv) -> Result<Self, String> {
        if !valid_id(id) {
            return Err("Invalid tmux session ID".to_owned());
        }
        if command.contains('\0') {
            return Err("Invalid tmux command: contains a NUL byte".to_owned());
        }
        if !cwd.is_dir() {
            return Err(format!("Directory does not exist: {}", cwd.display()));
        }
        let binary = env::current_exe().map_err(|error| error.to_string())?;
        ensure_server()?;

        let session_name = format!("latch-{id}");
        let cwd = escape_format(cwd.as_os_str());
        let env_file = write_env_file(id, env)?;
        let pane = tmux(
            [
                "new-session",
                "-d",
                "-s",
                &session_name,
                "-x",
                "200",
                "-y",
                "50",
                "-P",
                "-F",
                "#{pane_id}",
                "-c",
            ]
            .map(OsStr::new)
            .into_iter()
            .chain([
                cwd.as_os_str(),
                OsStr::new("--"),
                binary.as_os_str(),
                OsStr::new("__pane"),
                OsStr::new(id),
                OsStr::new(command),
            ]),
        );
        let pane = match pane {
            Ok(pane) => pane,
            Err(error) => {
                let _ = fs::remove_file(&env_file);
                return Err(error);
            }
        };
        let mut session = Self {
            session_name,
            pane_id: pane.trim().to_owned(),
        };
        if let Err(error) = session.set_options(command) {
            session.kill();
            let _ = fs::remove_file(&env_file);
            return Err(error);
        }
        Ok(session)
    }

    fn set_options(&self, command: &str) -> Result<(), String> {
        tmux(["set-option", "-t", &self.pane_id, "remain-on-exit", "on"])?;
        let command_hex: String = command.bytes().map(|byte| format!("{byte:02x}")).collect();
        tmux([
            "set-option",
            "-t",
            &self.pane_id,
            COMMAND_OPTION,
            &command_hex,
        ])?;
        tmux([
            "set-option",
            "-t",
            &self.pane_id,
            PANE_OPTION,
            &self.pane_id,
        ])?;
        Ok(())
    }

    pub fn send(&mut self, text: &str) -> Result<(), String> {
        if text.is_empty() {
            return Ok(());
        }
        // tmux reports success when send-keys targets an already dead pane.
        if !self.pane_alive()? {
            return Err("Cannot send input to a closed tmux pane".into());
        }
        let mut literal_start = 0;
        let mut offset = 0;
        while offset < text.len() {
            let rest = &text[offset..];
            if let Some((sequence, key)) = KEY_MAP
                .iter()
                .find(|(sequence, _)| rest.starts_with(sequence))
            {
                self.send_literal(&text[literal_start..offset])?;
                tmux(["send-keys", "-t", &self.pane_id, key])?;
                offset += sequence.len();
                literal_start = offset;
            } else {
                offset += rest.chars().next().unwrap().len_utf8();
                if offset - literal_start >= MAX_LITERAL_BYTES {
                    self.send_literal(&text[literal_start..offset])?;
                    literal_start = offset;
                }
            }
        }
        self.send_literal(&text[literal_start..])
    }

    fn send_literal(&self, text: &str) -> Result<(), String> {
        for part in text.split_inclusive('\0') {
            if let Some(prefix) = part.strip_suffix('\0') {
                if !prefix.is_empty() {
                    tmux(["send-keys", "-t", &self.pane_id, "-l", "--", prefix])?;
                }
                // A NUL byte cannot be passed in a subprocess argument.
                tmux(["send-keys", "-t", &self.pane_id, "-H", "00"])?;
            } else {
                tmux(["send-keys", "-t", &self.pane_id, "-l", "--", part])?;
            }
        }
        Ok(())
    }

    /// The visible screen and the lines that scrolled out of it.
    pub fn snapshot(&self) -> Result<String, String> {
        self.capture(&["-S", "-"])
    }

    /// Only the visible screen.
    pub fn screen(&self) -> Result<String, String> {
        self.capture(&[])
    }

    fn capture(&self, range: &[&str]) -> Result<String, String> {
        // -J joins the lines that the pane width split.
        let args = ["capture-pane", "-p", "-J", "-t", &self.pane_id];
        tmux(args.iter().chain(range)).map(|text| trim_capture(&text))
    }

    /// Make attaching harmless, and return the server socket and session name.
    /// Done on demand, so it also covers adopted sessions. Repeating it is safe.
    pub fn prepare_attach(&self, id: &str) -> Result<(String, String), String> {
        // A server-wide table whose only key leaves. tmux's own shortcuts
        // could open windows or select the session that keeps the server alive.
        tmux(["bind-key", "-T", KEY_TABLE, "C-]", "detach-client"])?;
        // Older versions hold Escape for half a second.
        tmux(["set-option", "-s", "escape-time", "10"])?;
        // Otherwise the session takes the size of the terminal and keeps it.
        tmux([
            "set-option",
            "-w",
            "-t",
            &self.pane_id,
            "window-size",
            "manual",
        ])?;
        // A larger terminal shows dots around the session, which look like a
        // display error. Versions that do not know the option keep them.
        tmux([
            "set-option",
            "-wq",
            "-t",
            &self.pane_id,
            "fill-character",
            " ",
        ])?;
        let status = format!(
            "#[reverse] latch {id} | Ctrl-] leaves it running\
             #{{?client_readonly, | read-only,}}#{{?pane_dead, | program ended,}} "
        );
        for (option, value) in [
            ("prefix", "None"),
            ("prefix2", "None"),
            ("key-table", KEY_TABLE),
            // Release the terminal instead of moving to another session.
            ("detach-on-destroy", "on"),
            ("status", "on"),
            ("status-format[0]", &status),
        ] {
            tmux(["set-option", "-t", &self.pane_id, option, value])?;
        }
        let socket = tmux([
            "display-message",
            "-p",
            "-t",
            &self.pane_id,
            "#{socket_path}",
        ])?;
        Ok((
            socket.trim_end_matches('\n').to_owned(),
            self.session_name.clone(),
        ))
    }

    pub fn alive(&self) -> bool {
        self.pane_alive().unwrap_or(false)
    }

    fn pane_alive(&self) -> Result<bool, String> {
        tmux(["display-message", "-p", "-t", &self.pane_id, "#{pane_dead}"])
            .map(|value| value.trim() == "0")
    }

    pub fn kill(&mut self) {
        let _ = tmux(["kill-session", "-t", &format!("={}", self.session_name)]);
    }
}

pub fn adopt() -> Vec<(String, String, Tmux)> {
    cleanup_env_files();
    let Ok(panes) = tmux([
        "list-panes",
        "-a",
        "-F",
        "#{session_name}\t#{pane_id}\t#{@latch-pane-id}\t#{@latch-command-hex}\t#{pane_start_command}",
    ]) else {
        return Vec::new();
    };
    let mut candidates: Vec<_> = panes
        .lines()
        .filter_map(|line| {
            let mut fields = line.splitn(5, '\t');
            let session_name = fields.next()?;
            let id = session_name
                .strip_prefix("latch-")
                .filter(|id| valid_id(id))?;
            let pane_id = fields.next()?;
            let managed_pane = fields.next()?;
            let index = pane_id.strip_prefix('%')?.parse::<u32>().ok()?;
            let command_hex = fields.next()?;
            let fallback = fields.next()?;
            let priority = (pane_id != managed_pane, index);
            Some((id, priority, session_name, pane_id, command_hex, fallback))
        })
        .collect();
    // Old sessions did not store their original pane ID. Prefer their oldest pane.
    candidates.sort_unstable_by_key(|&(id, priority, ..)| (id, priority));
    candidates.dedup_by_key(|candidate| candidate.0);
    candidates
        .into_iter()
        .map(|(id, _, session_name, pane_id, command_hex, fallback)| {
            let command = decode_command(command_hex).unwrap_or_else(|| {
                // The list format renders a missing option and an empty command alike.
                if command_hex.is_empty()
                    && tmux(["show-options", "-qv", "-t", pane_id, COMMAND_OPTION])
                        .is_ok_and(|value| value == "\n")
                {
                    String::new()
                } else {
                    fallback.to_owned()
                }
            });
            (
                id.to_owned(),
                command,
                Tmux {
                    session_name: session_name.to_owned(),
                    pane_id: pane_id.to_owned(),
                },
            )
        })
        .collect()
}

pub fn stop_server() {
    let _ = tmux(["kill-server"]);
}

pub fn pane_main() -> Result<(), String> {
    let mut args = env::args_os().skip(2);
    let (Some(id), Some(command), None) = (args.next(), args.next(), args.next()) else {
        return Err("Invalid tmux pane command".to_owned());
    };
    let id = id
        .to_str()
        .filter(|id| valid_id(id))
        .ok_or("Invalid pane ID")?;
    if env::var_os("TMUX_PANE").is_none() {
        return Err("Expected a tmux pane".into());
    }
    let path = env_dir()
        .ok_or("Missing pane directory")?
        .join(format!("{id}.json"));
    let contents = fs::read(&path);
    let removal = fs::remove_file(&path);
    let contents = contents.map_err(|error| format!("Cannot read tmux environment: {error}"))?;
    removal.map_err(|error| format!("Cannot remove tmux environment: {error}"))?;
    let launch: LaunchEnv = serde_json::from_slice(&contents)
        .map_err(|error| format!("Invalid tmux environment: {error}"))?;
    let mut session_env: BTreeMap<String, OsString> = launch
        .vars
        .into_iter()
        .map(|(key, value)| (key, value.into()))
        .collect();
    for key in PANE_ENV {
        session_env.remove(key);
        if let Some(value) = env::var_os(key) {
            session_env.insert(key.to_owned(), value);
        }
    }
    let cwd = env::current_dir().map_err(|error| error.to_string())?;
    session_env.insert("PWD".to_owned(), cwd.into_os_string());
    let shell = env::var_os("SHELL")
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| "/bin/sh".into());
    apply_umask(launch.umask);
    let error = Command::new(&shell)
        .arg("-c")
        .arg(command)
        .env_clear()
        .envs(session_env)
        .exec();
    Err(format!("Cannot execute tmux pane shell: {error}"))
}

// -J also keeps trailing spaces, which would break patterns such as `^>>> ?$`.
fn trim_capture(capture: &str) -> String {
    let lines: Vec<_> = capture.lines().map(str::trim_end).collect();
    let mut content = lines.join("\n").trim_end().to_owned();
    if capture.ends_with('\n') {
        content.push('\n');
    }
    content
}

fn valid_id(id: &str) -> bool {
    id.len() == 8 && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn decode_command(hex: &str) -> Option<String> {
    if hex.is_empty() || !hex.is_ascii() || !hex.len().is_multiple_of(2) {
        return None;
    }
    let bytes = (0..hex.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&hex[i..i + 2], 16))
        .collect::<Result<Vec<_>, _>>()
        .ok()?;
    String::from_utf8(bytes).ok()
}

fn ensure_server() -> Result<(), String> {
    if tmux(["info"]).is_err() {
        // Another process may create the holder while we start the server.
        let _ = tmux([
            "new-session",
            "-d",
            "-s",
            "_holder",
            "-x",
            "200",
            "-y",
            "50",
            "sh -c 'sleep infinity'",
        ]);
    }
    // Set this before spawning the pane so even an instant exit is retained.
    tmux(["set-option", "-g", "remain-on-exit", "on"])?;
    // Keep tmux's dead-pane status banner out of captured program output.
    tmux(["set-option", "-gq", "remain-on-exit-format", ""])?;
    // Do not copy a screen that the program clears into the history we read.
    tmux(["set-option", "-gwq", "scroll-on-clear", "off"])?;
    Ok(())
}

fn tmux<I, S>(args: I) -> Result<String, String>
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    let mut args = args.into_iter();
    let subcommand = args.next().expect("tmux subcommand");
    let output = tmux_command()
        .args(["-L", TMUX_LABEL])
        .arg(&subcommand)
        .args(args.map(|arg| escape_separator(arg.as_ref())))
        .output()
        .map_err(|error| format!("Cannot execute tmux: {error}"))?;
    if !output.status.success() {
        return Err(format!(
            "tmux {} failed: {}",
            subcommand.as_ref().to_string_lossy(),
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

/// The tmux client that shows a session in the caller's terminal.
pub fn attach_command(socket: &str, session: &str, read_only: bool) -> Command {
    let mut command = tmux_command();
    // -E: do not copy variables of this client into the session.
    command.args(["-S", socket, "attach-session", "-E"]);
    if read_only {
        command.arg("-r");
    }
    command.args(["-t", &format!("={session}")]);
    command
}

fn tmux_command() -> Command {
    // The server keeps the environment that starts it, and each session copies
    // variables such as SSH_AUTH_SOCK from the client that creates it.
    let mut command = Command::new("tmux");
    command
        .env_clear()
        .envs(env::vars_os().filter(|(name, _)| allowed_in_tmux(name)));
    command
}

fn allowed_in_tmux(name: &OsStr) -> bool {
    TMUX_ENV.iter().any(|allowed| name == *allowed) || name.as_bytes().starts_with(b"LC_")
}

pub(crate) fn escape_separator(arg: &OsStr) -> OsString {
    let mut bytes = arg.as_bytes().to_vec();
    if bytes.last() == Some(&b';') {
        // tmux parses a trailing semicolon as a command separator even after --.
        bytes.insert(bytes.len() - 1, b'\\');
    }
    OsString::from_vec(bytes)
}

pub(crate) fn escape_format(arg: &OsStr) -> OsString {
    // tmux expands formats in new-session's -c option.
    let mut bytes = Vec::new();
    for &byte in arg.as_bytes() {
        if byte == b'#' {
            bytes.push(b'#');
        }
        bytes.push(byte);
    }
    OsString::from_vec(bytes)
}

fn env_dir() -> Option<PathBuf> {
    Some(env::home_dir()?.join(".latch/env"))
}

fn write_env_file(id: &str, env: &LaunchEnv) -> Result<PathBuf, String> {
    let dir = env_dir().ok_or_else(|| "Cannot locate the tmux environment directory".to_owned())?;
    let path = dir.join(format!("{id}.json"));
    prepare_env_dir(dir.parent().expect(".latch directory"))?;
    prepare_env_dir(&dir)?;
    let file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&path)
        .map_err(|error| format!("Cannot create tmux environment file: {error}"))?;
    let result = file
        .set_permissions(Permissions::from_mode(0o600))
        .map_err(|error| error.to_string())
        .and_then(|()| serde_json::to_writer(file, env).map_err(|error| error.to_string()));
    if let Err(error) = result {
        let _ = fs::remove_file(&path);
        return Err(format!("Cannot write tmux environment file: {error}"));
    }
    Ok(path)
}

fn prepare_env_dir(dir: &Path) -> Result<(), String> {
    let result = DirBuilder::new().mode(0o700).create(dir);
    if let Err(error) = result
        && error.kind() != std::io::ErrorKind::AlreadyExists
    {
        return Err(format!("Cannot create tmux environment directory: {error}"));
    }
    if !fs::symlink_metadata(dir).is_ok_and(|m| m.is_dir()) {
        return Err("Expected a tmux environment directory".into());
    }
    fs::set_permissions(dir, Permissions::from_mode(0o700))
        .map_err(|error| format!("Cannot set tmux environment directory permissions: {error}"))
}

fn cleanup_env_files() {
    let Some(dir) = env_dir() else { return };
    if !fs::symlink_metadata(&dir).is_ok_and(|m| m.is_dir()) {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let Ok(metadata) = entry.metadata() else {
            continue;
        };
        if entry
            .file_name()
            .to_str()
            .and_then(|s| s.strip_suffix(".json"))
            .is_some_and(valid_id)
            && metadata.is_file()
            && metadata
                .modified()
                .ok()
                .and_then(|mtime| mtime.elapsed().ok())
                .is_some_and(|age| age > Duration::from_secs(60))
        {
            let _ = fs::remove_file(entry.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn adoption_uses_exact_ids_and_utf8_metadata() {
        assert!(valid_id("ab5700cd"));
        for other in ["_holder", "123", "abcdefgh", "a0000000x"] {
            assert!(!valid_id(other));
        }
        assert_eq!(decode_command("63617420c3b1").as_deref(), Some("cat ñ"));
        assert!(decode_command("0ff").is_none());
        assert!(decode_command("ff").is_none());
    }

    #[test]
    fn captures_have_no_trailing_spaces_or_blank_lines() {
        assert_eq!(trim_capture("a  \n  b \n\nc\n   \n\n"), "a\n  b\n\nc\n");
        assert_eq!(trim_capture("\n\n"), "\n");
        assert_eq!(trim_capture(""), "");
    }
}
