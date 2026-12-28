//! A single reader owns the drain cursor. Writers can interleave with a wait.
use crate::{pty::Pty, tmux::Tmux};
use fancy_regex::Regex;
use nix::sys::stat::{Mode, umask};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::BTreeMap,
    path::Path,
    sync::{LazyLock, Mutex, MutexGuard, TryLockError},
    thread,
    time::{Duration, Instant},
};

// rust/pilot/ansi_corpus.json covers each branch.
// Every branch tolerates a cut sequence, so cleaning a partial capture never exposes parameters.
static ANSI: LazyLock<regex::Regex> = LazyLock::new(|| {
    regex::Regex::new(concat!(
        // CSI: parameters, intermediates, final byte.
        r"(?:\x1b\[|\u009b)[0-?]*[ -/]*[@-~]?",
        // DCS, SOS, PM and APC may span lines, but only when ST closes them.
        // Stop at another introducer to keep repeated searches linear.
        r"|(?:\x1b[PX^_]|[\u0090\u0098\u009e\u009f])",
        r"[^\x07\x18\x1a\x1b\u0090\u0098\u009b-\u009f]*(?:\x1b\\|\u009c)",
        // OSC and unterminated strings end at the line, so later lines survive.
        r"|(?:\x1b[\]PX^_]|[\u0090\u0098\u009d-\u009f])",
        r"[^\x07\x18\x1a\x1b\r\n\u0090\u0098\u009b-\u009f]*(?:\x07|\x1b\\|\u009c)?",
        // Other C1 controls and ESC with optional intermediate and final bytes.
        r"|[\u0080-\u009f]|\x1b(?:[ -/]+[0-~]?|[0-~])?",
    ))
    .expect("ANSI regex")
});

pub fn cleaned(text: &str, strip: bool) -> Cow<'_, str> {
    if strip {
        ANSI.replace_all(text, "")
    } else {
        Cow::Borrowed(text)
    }
}

#[derive(Deserialize, Serialize)]
pub struct LaunchEnv {
    pub vars: BTreeMap<String, String>,
    pub umask: Option<u32>,
}

// Only the launch helpers change their process umask.
pub fn apply_umask(mask: Option<u32>) {
    if let Some(mask) = mask {
        umask(Mode::from_bits_truncate(mask));
    }
}

pub struct Session {
    pub id: String,
    command: String,
    adopted: bool,
    // Held by output and wait, never by send, list or kill.
    cursor: Mutex<String>,
    backend: Mutex<Option<Backend>>,
}

enum Backend {
    Pty(Pty),
    Tmux(Tmux),
}

impl Backend {
    fn alive(&mut self) -> bool {
        match self {
            Self::Pty(p) => p.alive(),
            Self::Tmux(t) => t.alive(),
        }
    }
}

impl Session {
    pub fn start(
        id: String,
        command: String,
        backend: &str,
        cwd: &Path,
        env: &LaunchEnv,
    ) -> Result<Self, String> {
        if !cwd.is_dir() {
            return Err(format!("Directory does not exist: {}", cwd.display()));
        }
        let session = match backend {
            "pty" => Backend::Pty(Pty::start(&command, cwd, env)?),
            "tmux" => Backend::Tmux(Tmux::start(&id, &command, cwd, env)?),
            _ => return Err("Unknown backend".into()),
        };
        Ok(Self::new(id, command, session, false))
    }

    pub fn adopt((id, command, pane): (String, String, Tmux)) -> Self {
        Self::new(id, command, Backend::Tmux(pane), true)
    }

    fn new(id: String, command: String, backend: Backend, adopted: bool) -> Self {
        Self {
            id,
            command,
            adopted,
            cursor: Mutex::default(),
            backend: Mutex::new(Some(backend)),
        }
    }

    pub fn describe(&self) -> Option<Value> {
        let mut slot = self.backend.lock().unwrap();
        let b = slot.as_mut()?;
        let name = match b {
            Backend::Pty(_) => "pty",
            Backend::Tmux(_) => "tmux",
        };
        Some(
            json!({"id":self.id,"command":self.command,"alive":b.alive(),"backend":name,"adopted":self.adopted}),
        )
    }

    // Do not leave exited children as zombies when nobody requests a listing.
    // The PTY keeps any unread final bytes for the next reader.
    pub fn reap(&self) {
        if let Ok(mut slot) = self.backend.try_lock()
            && let Some(Backend::Pty(p)) = slot.as_mut()
        {
            p.alive();
        }
    }

    pub fn alive(&self) -> bool {
        self.backend
            .lock()
            .unwrap()
            .as_mut()
            .is_some_and(Backend::alive)
    }

    pub fn kill(&self, keep_panes: bool) {
        match self.backend.lock().unwrap().take() {
            Some(Backend::Pty(mut p)) => p.kill(),
            Some(Backend::Tmux(mut t)) if !keep_panes => t.kill(),
            _ => (),
        }
    }

    pub fn send(&self, text: &str) -> Result<(), String> {
        match self.backend.lock().unwrap().as_mut() {
            Some(Backend::Pty(p)) => p.send(text),
            Some(Backend::Tmux(t)) => t.send(text),
            None => Err("Session closed".into()),
        }
    }

    // Queueing behind an earlier reader counts against this request's budget.
    // A busy cursor has no output available to a second reader.
    fn reader_until(&self, deadline: Instant) -> Result<Option<MutexGuard<'_, String>>, String> {
        loop {
            match self.cursor.try_lock() {
                Ok(cursor) => return Ok(Some(cursor)),
                Err(TryLockError::Poisoned(_)) => return Err("Reader failed".into()),
                Err(TryLockError::WouldBlock) => {
                    let remaining = deadline.saturating_duration_since(Instant::now());
                    if remaining.is_zero() {
                        return Ok(None);
                    }
                    thread::sleep(remaining.min(Duration::from_millis(5)));
                }
            }
        }
    }

    pub fn output(&self, strip: bool) -> Result<Value, String> {
        let deadline = Instant::now() + Duration::from_millis(200);
        let Some(mut cursor) = self.reader_until(deadline)? else {
            return Ok(json!({"output":""}));
        };
        let mut text = String::new();
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            let (chunk, eof) = {
                let mut slot = self.backend.lock().unwrap();
                match slot.as_mut() {
                    Some(Backend::Pty(p)) => {
                        // Let the kernel refill the PTY queue between blocks of a burst.
                        let wait = if text.is_empty() {
                            left.min(Duration::from_millis(15))
                        } else {
                            left.min(Duration::from_millis(2))
                        };
                        p.read(wait)?
                    }
                    Some(Backend::Tmux(t)) => {
                        let full = t.snapshot()?;
                        text.push_str(full.strip_prefix(cursor.as_str()).unwrap_or(&full));
                        *cursor = full;
                        break;
                    }
                    None => return Err("Session closed".into()),
                }
            };
            text.push_str(&chunk);
            if eof || (chunk.is_empty() && !text.is_empty()) || Instant::now() >= deadline {
                break;
            }
            thread::yield_now();
        }
        Ok(json!({"output":cleaned(&text,strip)}))
    }

    /// The visible tmux screen, or None for a PTY. It leaves the cursor alone,
    /// so it answers during a wait and consumes nothing.
    pub fn screen(&self) -> Result<Option<String>, String> {
        match self.backend.lock().unwrap().as_ref() {
            Some(Backend::Tmux(t)) => t.screen().map(Some),
            Some(Backend::Pty(_)) => Ok(None),
            None => Err("Session closed".into()),
        }
    }

    /// The tmux socket and session name for a person to attach, or None for a PTY.
    pub fn prepare_attach(&self) -> Result<Option<(String, String)>, String> {
        match self.backend.lock().unwrap().as_ref() {
            Some(Backend::Tmux(t)) => t.prepare_attach(&self.id).map(Some),
            Some(Backend::Pty(_)) => Ok(None),
            None => Err("Session closed".into()),
        }
    }

    pub fn wait(&self, pattern: Regex, timeout: Duration, strip: bool) -> Result<Value, String> {
        let deadline = Instant::now() + timeout;
        let Some(mut cursor) = self.reader_until(deadline)? else {
            return Ok(json!({"found":false,"output":""}));
        };
        let mut captured = String::new();
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            let (eof, pane, changed) = {
                let mut slot = self.backend.lock().unwrap();
                if left.is_zero() && slot.as_mut().is_some_and(Backend::alive) {
                    break;
                }
                match slot.as_mut() {
                    None => (true, false, false),
                    Some(Backend::Pty(p)) => {
                        let (chunk, eof) = p.read(left.min(Duration::from_millis(15)))?;
                        captured.push_str(&chunk);
                        (
                            eof || (left.is_zero() && chunk.is_empty()),
                            false,
                            !chunk.is_empty(),
                        )
                    }
                    Some(Backend::Tmux(t)) => {
                        let alive = t.alive();
                        let full = t.snapshot()?;
                        let chunk = match full.strip_prefix(cursor.as_str()) {
                            Some(delta) => delta,
                            None => {
                                // A redraw replaces what was captured so far.
                                captured.clear();
                                &full
                            }
                        };
                        let changed = !chunk.is_empty();
                        captured.push_str(chunk);
                        *cursor = full;
                        (!alive, true, changed)
                    }
                }
            };
            if changed
                && pattern
                    .is_match(cleaned(&captured, strip).as_ref())
                    .map_err(|_| "Regex evaluation limit exceeded")?
            {
                return Ok(json!({"found":true,"output":captured}));
            }
            if eof {
                return Ok(json!({"found":false,"output":captured,"reason":"eof"}));
            }
            if pane {
                thread::sleep(
                    Duration::from_millis(50)
                        .min(deadline.saturating_duration_since(Instant::now())),
                );
            } else if !changed {
                // Give pending writers a chance to acquire the terminal lock.
                thread::sleep(Duration::from_millis(1));
            }
        }
        Ok(json!({"found":false,"output":captured}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cleans_the_shared_corpus() {
        let corpus: Vec<BTreeMap<String, String>> =
            serde_json::from_str(include_str!("../pilot/ansi_corpus.json")).unwrap();
        assert!(!corpus.is_empty());
        for case in corpus {
            assert_eq!(
                cleaned(&case["raw"], true),
                case["clean"],
                "{}",
                case["name"]
            );
            assert_eq!(cleaned(&case["raw"], false), case["raw"]);
        }
    }

    #[test]
    fn cleans_large_captures_in_linear_time() {
        // Quadratic behavior would take minutes on any of these.
        let started = Instant::now();
        for (unit, tail) in [
            ("\x1b", ""),
            ("\x1b]", ""),
            ("\x1bP", ""),
            ("\x1bPtext\n", "\x1b\\"),
            ("\u{90}text\n", "\u{9c}"),
            ("\x1b[", ""),
            ("\x1b[31mred\x1b[0m\r\n", ""),
        ] {
            cleaned(&(unit.repeat(1_000_000 / unit.len()) + tail), true);
        }
        for start in ["\x1b[", "\x1b]", "\x1bP", "\x1b("] {
            let fill = if start == "\x1b(" { " " } else { "0" };
            assert_eq!(
                cleaned(&(start.to_owned() + &fill.repeat(1_000_000)), true),
                ""
            );
        }
        assert!(started.elapsed() < Duration::from_secs(20));
    }
}
