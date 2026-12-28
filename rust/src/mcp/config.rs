use crate::{pty::Pty, session::LaunchEnv};
use nix::{fcntl::OFlag, unistd::geteuid};
use regex::{Regex, RegexBuilder};
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    fs::{self, DirBuilder, File, OpenOptions, Permissions},
    io::Read,
    os::{
        fd::AsRawFd,
        unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
    },
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    programs: BTreeMap<String, Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    argv: Vec<String>,
    cwd: PathBuf,
    #[serde(default)]
    approval: Approval,
    input_pattern: Option<String>,
}

#[derive(Deserialize, Default, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Approval {
    #[default]
    Interactive,
    Preapproved,
}

pub struct Program {
    entry: Entry,
    input: Option<Regex>,
}

pub fn pattern(source: &str) -> Result<Regex, &'static str> {
    if source.is_empty() || source.len() > 512 {
        return Err("invalid_pattern");
    }
    compile(source)
}

fn compile(source: &str) -> Result<Regex, &'static str> {
    RegexBuilder::new(source)
        .size_limit(256 * 1024)
        .dfa_size_limit(512 * 1024)
        .build()
        .map_err(|_| "invalid_pattern")
}

pub fn load(path: &Path) -> Result<BTreeMap<String, Program>, String> {
    if !path.is_absolute() || !path.is_file() {
        return Err("Expected an absolute configuration file path".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .and_then(|file| file.take(65537).read_to_end(&mut bytes))
        .map_err(|e| e.to_string())?;
    if bytes.len() > 65536 {
        return Err("Configuration exceeds 64 KiB".into());
    }
    let config: Config =
        serde_json::from_slice(&bytes).map_err(|_| "Invalid configuration JSON")?;
    if !(1..=32).contains(&config.programs.len()) {
        return Err("Configure 1 to 32 programs".into());
    }
    config
        .programs
        .into_iter()
        .map(|(name, entry)| {
            if !(1..=48).contains(&name.len())
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
                || !entry
                    .argv
                    .first()
                    .is_some_and(|s| Path::new(s).is_absolute())
                || entry.argv.iter().any(|arg| arg.contains('\0'))
                || !entry.cwd.is_absolute()
                || !entry.cwd.is_dir()
            {
                return Err(
                    "Expected a program alias, absolute executable and existing absolute cwd"
                        .into(),
                );
            }
            let input = entry
                .input_pattern
                .as_deref()
                .map(|s| {
                    // Validate the expression independently before adding full-line anchors.
                    pattern(s)?;
                    compile(&format!(r"\A(?:{s})\z"))
                })
                .transpose()?;
            Ok((name, Program { entry, input }))
        })
        .collect()
}

pub fn random_id() -> Result<String, &'static str> {
    let mut bytes = [0u8; 16];
    getrandom::fill(&mut bytes).map_err(|_| "random_failed")?;
    Ok(format!("{:032x}", u128::from_le_bytes(bytes)))
}

pub struct Home {
    path: PathBuf,
    // Hold the original inode so it cannot be reused after removal.
    directory: File,
}

impl Home {
    pub fn create() -> Result<Self, String> {
        let dir = Path::new("/tmp").join(format!("latch-mcp-{}", random_id()?));
        DirBuilder::new()
            .mode(0o700)
            .create(&dir)
            .map_err(|e| e.to_string())?;
        let directory = OpenOptions::new()
            .read(true)
            .custom_flags((OFlag::O_PATH | OFlag::O_DIRECTORY | OFlag::O_NOFOLLOW).bits())
            .open(&dir)
            .map_err(|e| e.to_string())?;
        let metadata = directory.metadata().map_err(|e| e.to_string())?;
        if metadata.uid() != geteuid().as_raw() {
            return Err("Expected a private MCP directory".into());
        }
        if metadata.mode() & 0o7777 != 0o700 {
            // Set the exact mode on the new directory even under a stricter umask.
            fs::set_permissions(
                format!("/proc/self/fd/{}", directory.as_raw_fd()),
                Permissions::from_mode(0o700),
            )
            .map_err(|e| e.to_string())?;
        }
        let home = Self {
            path: dir,
            directory,
        };
        if !home.is_current() {
            return Err("Expected a private MCP directory".into());
        }
        Ok(home)
    }

    fn is_current(&self) -> bool {
        fs::symlink_metadata(&self.path).is_ok_and(|metadata| {
            metadata.is_dir()
                && metadata.uid() == geteuid().as_raw()
                && metadata.mode() & 0o7777 == 0o700
                && self.directory.metadata().is_ok_and(|original| {
                    metadata.dev() == original.dev() && metadata.ino() == original.ino()
                })
        })
    }

    fn for_launch(&mut self) -> Result<&Path, String> {
        if !self.is_current() {
            *self = Self::create()?;
        }
        Ok(&self.path)
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        if self.is_current() {
            let _ = fs::remove_dir_all(&self.path);
        }
    }
}

impl Program {
    pub fn interactive(&self) -> bool {
        self.entry.approval == Approval::Interactive
    }

    pub fn allows(&self, text: &str) -> bool {
        text.len() <= 1024
            && !text
                .chars()
                .any(|ch| ch.is_control() || matches!(ch, '\u{2028}' | '\u{2029}'))
            && self
                .input
                .as_ref()
                .map_or_else(|| self.interactive(), |re| re.is_match(text))
    }

    pub fn launch(&self, home: &mut Home) -> Result<Pty, &'static str> {
        let path = home.for_launch().map_err(|_| "launch_failed")?;
        let private = path.to_string_lossy().into_owned();
        let env = LaunchEnv {
            vars: BTreeMap::from([
                ("HOME".into(), private.clone()),
                ("TMPDIR".into(), private),
                ("PATH".into(), "/usr/bin:/bin".into()),
                ("TERM".into(), "xterm-256color".into()),
                ("LANG".into(), "C.UTF-8".into()),
            ]),
            umask: Some(0o077),
        };
        Pty::start_argv(&self.entry.argv, &self.entry.cwd, &env).map_err(|_| "launch_failed")
    }
}
