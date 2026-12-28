//! Manage a single insertion. The receipt never contains a copy of the
//! host's settings. Publish it first so an interrupted write is recoverable.
use super::{config, registration::Host};
use clap::Args;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, File, OpenOptions, TryLockError},
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

const LIMIT: u64 = 4 * 1024 * 1024;
const LOCK_TIMEOUT: Duration = Duration::from_secs(30);
const CONFLICT: &str = "Host file or receipt changed. Review both files before proceeding";

#[derive(Args)]
pub struct Options {
    host: Host,
    /// Absolute path to the host's settings file in an existing directory.
    #[arg(long)]
    file: PathBuf,
    /// Absolute path to Latch's operator policy.
    #[arg(long, required_unless_present = "remove", conflicts_with = "remove")]
    config: Option<PathBuf>,
    /// Absolute executable path to register. Defaults to this binary.
    #[arg(long, conflicts_with = "remove")]
    binary: Option<PathBuf>,
    /// Write the previewed registration.
    #[arg(long, conflicts_with = "remove")]
    apply: bool,
    /// Restore the original file if the managed registration is unchanged.
    #[arg(long)]
    remove: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    host: Host,
    before: Option<String>,
    after: String,
    offset: usize,
    length: usize,
}

fn digest(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

struct Document {
    text: String,
    mode: u32,
}

fn read(path: &Path) -> io::Result<Option<Document>> {
    let file = match OpenOptions::new()
        .read(true)
        .custom_flags(nix::libc::O_NOFOLLOW | nix::libc::O_NONBLOCK)
        .open(path)
    {
        Ok(f) => f,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    let meta = file.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.uid() != nix::unistd::Uid::effective().as_raw()
    {
        return Err(io::Error::other(
            "Expected an owned regular file without links",
        ));
    }
    let mut text = String::new();
    if file.take(LIMIT + 1).read_to_string(&mut text)? > LIMIT as usize {
        return Err(io::Error::other("Host file exceeds 4 MiB"));
    }
    Ok(Some(Document {
        text,
        mode: meta.mode() & 0o777,
    }))
}

pub fn publish(path: &Path, text: &str, mode: u32, replace: bool) -> io::Result<()> {
    let tmp = path.with_file_name(format!(
        ".latch-{}.tmp",
        config::random_id().map_err(io::Error::other)?
    ));
    let mut out = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)?;
    let result = (|| {
        out.write_all(text.as_bytes())?;
        out.set_permissions(fs::Permissions::from_mode(mode))?;
        out.sync_all()?;
        if replace {
            fs::rename(&tmp, path)
        } else {
            // Refuse to replace a file created after the initial inspection.
            fs::hard_link(&tmp, path)
        }
    })();
    if !replace || result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

fn lock_directory(directory: &File, path: &Path, timeout: Duration) -> io::Result<()> {
    let start = Instant::now();
    loop {
        match directory.try_lock() {
            Ok(()) => return Ok(()),
            Err(TryLockError::Error(err)) => return Err(err),
            Err(TryLockError::WouldBlock) => {}
        }
        let remaining = timeout.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                format!("Another process holds the lock on {}", path.display()),
            ));
        }
        thread::sleep(remaining.min(Duration::from_millis(50)));
    }
}

impl Options {
    pub fn run(&self) -> Result<Value, String> {
        self.execute().map_err(|e| e.to_string())
    }

    fn execute(&self) -> io::Result<Value> {
        let parent = self
            .file
            .parent()
            .ok_or_else(|| io::Error::other("Expected an absolute host file path"))?;
        if !self.file.is_absolute() || parent.canonicalize()? != parent {
            return Err(io::Error::other(
                "Use an absolute host path without symlink components",
            ));
        }
        let name = self
            .file
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or_else(|| io::Error::other("Invalid host file name"))?;
        let receipt = parent.join(format!(".{name}.latch-native.json"));
        // Lock the directory itself so a preview creates no files.
        let directory = File::open(parent)?;
        lock_directory(&directory, parent, LOCK_TIMEOUT)?;
        let current = read(&self.file)?;
        let text = current.as_ref().map(|doc| doc.text.as_str());
        let mode = current.as_ref().map_or(0o600, |doc| doc.mode);
        let state = read(&receipt)?
            .map(|doc| serde_json::from_str::<Receipt>(&doc.text))
            .transpose()
            .map_err(|_| io::Error::other(CONFLICT))?;
        let mut report = json!({"host":self.host,"file":self.file,"receipt":receipt});
        let conflict = || io::Error::other(CONFLICT);
        let mut original = text.map(str::to_owned);
        let mut installed = false;
        if let Some(state) = &state {
            if self.host != state.host {
                return Err(conflict());
            }
            if text.map(digest).as_ref() == Some(&state.after) {
                installed = true;
                let restored = original.as_mut().ok_or_else(conflict)?;
                let end = state
                    .offset
                    .checked_add(state.length)
                    .ok_or_else(conflict)?;
                if restored.get(state.offset..end).is_none() {
                    return Err(conflict());
                }
                restored.replace_range(state.offset..end, "");
                if state.before.is_none() && restored.is_empty() {
                    original = None;
                }
            }
            if original.as_deref().map(digest) != state.before {
                return Err(conflict());
            }
        }
        if self.remove {
            if state.is_none() {
                return Err(io::Error::other(
                    "No managed registration receipt for this file",
                ));
            }
            if installed {
                if let Some(content) = original {
                    publish(&self.file, &content, mode, true)?;
                } else {
                    fs::remove_file(&self.file)?;
                }
                directory.sync_all()?;
            }
            fs::remove_file(receipt)?;
            directory.sync_all()?;
            report["status"] = json!("removed");
            return Ok(report);
        }
        let policy = self
            .config
            .as_deref()
            .ok_or_else(|| io::Error::other("Missing policy"))?;
        let policy_path = policy.canonicalize()?;
        if policy_path == self.file || policy_path == receipt {
            return Err(conflict());
        }
        config::load(policy).map_err(io::Error::other)?;
        let binary = match &self.binary {
            Some(path) => path.clone(),
            None => env::current_exe()?,
        };
        if !binary.is_absolute()
            || !binary.is_file()
            || binary.metadata()?.mode() & 0o111 == 0
            || binary.canonicalize()? == self.file
            || binary.canonicalize()? == receipt
            || binary.to_str().is_none()
            || policy.to_str().is_none()
        {
            return Err(io::Error::other(
                "Use absolute UTF-8 paths and an executable binary",
            ));
        }
        let entry = self.host.entry(&binary, policy);
        let mut updated = original.as_deref().unwrap_or_default().to_owned();
        let (offset, fragment) = self
            .host
            .insertion(&updated, &entry)
            .map_err(io::Error::other)?;
        updated.insert_str(offset, &fragment);
        if updated.len() > LIMIT as usize {
            return Err(io::Error::other("Result exceeds 4 MiB"));
        }
        report["registration"] = json!({"latch_native":entry});
        let after = digest(&updated);
        if state.as_ref().is_some_and(|s| s.after != after) {
            return Err(conflict());
        }
        report["status"] = if installed {
            json!("unchanged")
        } else if !self.apply {
            json!("preview")
        } else {
            if state.is_none() {
                let record = Receipt {
                    host: self.host,
                    before: text.map(digest),
                    after,
                    offset,
                    length: fragment.len(),
                };
                publish(&receipt, &serde_json::to_string(&record)?, 0o600, false)?;
                directory.sync_all()?;
            }
            publish(&self.file, &updated, mode, current.is_some())?;
            directory.sync_all()?;
            json!("applied")
        };
        Ok(report)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn directory_lock_times_out_and_can_be_retried() {
        let path = nix::unistd::mkdtemp("/tmp/latch-setup-XXXXXX").unwrap();
        let held = File::open(&path).unwrap();
        let contender = File::open(&path).unwrap();
        held.lock().unwrap();

        let timeout = Duration::from_millis(20);
        let start = Instant::now();
        let result = lock_directory(&contender, &path, timeout);
        let elapsed = start.elapsed();
        drop(held);
        let retry = lock_directory(&contender, &path, timeout);
        fs::remove_dir(&path).unwrap();

        let err = result.unwrap_err();
        assert!(elapsed >= timeout, "Lock wait ended after {elapsed:?}");
        assert_eq!(err.kind(), io::ErrorKind::TimedOut);
        assert_eq!(
            err.to_string(),
            format!("Another process holds the lock on {}", path.display())
        );
        retry.unwrap();
    }
}
