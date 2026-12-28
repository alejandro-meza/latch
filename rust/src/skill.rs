//! Install the `latch` skill where agents look for it, without touching a copy
//! that someone else wrote.
use crate::{Failure, mcp::setup::publish, text::escape_controls};
use clap::{Args, Subcommand, ValueEnum};
use nix::unistd::Uid;
use serde::{Deserialize, Serialize, Serializer};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{self, ErrorKind},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

const SKILL: &str = include_str!("../../skills/latch/SKILL.md");
const VERSION: &str = env!("CARGO_PKG_VERSION");
const FILE: &str = "SKILL.md";
/// Tells a copy written by an older release from one that a person edited.
const SEAL: &str = ".latch-seal.json";

#[derive(Subcommand)]
pub enum Action {
    /// Show where the skill is installed and whether it is up to date.
    Status {
        /// Project to inspect. Defaults to the current one.
        #[arg(long, value_name = "DIR")]
        project: Option<PathBuf>,
    },
    /// Install or update the skill.
    Install(Change),
    /// Remove the skill.
    Remove(Change),
}

#[derive(Args)]
#[command(group = clap::ArgGroup::new("scope").required(true))]
pub struct Change {
    /// `claude` is for Claude Code. `agents` is the folder that Codex, Kimi,
    /// OpenCode, Cline, Goose, Kilo, Pi and Antigravity share.
    #[arg(required = true)]
    destinations: Vec<Destination>,
    /// Use it in all your projects.
    #[arg(long, group = "scope")]
    user: bool,
    /// Use it in one project. Defaults to the current one.
    #[arg(long, group = "scope", value_name = "DIR", num_args = 0..=1)]
    project: Option<Option<PathBuf>>,
    /// Discard the changes that someone made to the copy.
    #[arg(long)]
    force: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, ValueEnum, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Destination {
    Claude,
    Agents,
}

impl Destination {
    const ALL: [Self; 2] = [Self::Claude, Self::Agents];

    fn folder(self) -> &'static str {
        match self {
            Self::Claude => ".claude",
            Self::Agents => ".agents",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum State {
    Missing,
    Current,
    /// Written by another release and not edited since.
    Outdated,
    /// Edited, or written by something else.
    Modified,
    /// Reached through a symbolic link, so its owner is elsewhere.
    Linked,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Scope {
    User,
    Project,
}

#[derive(Serialize, Deserialize)]
struct Seal {
    version: String,
    sha256: String,
}

#[derive(Serialize)]
pub struct Copy {
    pub scope: Scope,
    pub destination: Destination,
    #[serde(serialize_with = "serialize_path")]
    pub path: PathBuf,
    pub state: State,
    #[serde(skip_serializing_if = "Option::is_none")]
    result: Option<&'static str>,
    #[serde(skip)]
    skills: PathBuf,
}

fn serialize_path<S: Serializer>(path: &Path, serializer: S) -> Result<S::Ok, S::Error> {
    serializer.collect_str(&path.display())
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn read(path: &Path) -> io::Result<Option<Vec<u8>>> {
    match fs::read(path) {
        Ok(bytes) => Ok(Some(bytes)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error),
    }
}

fn is_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|data| data.file_type().is_symlink())
}

impl Copy {
    fn inspect(scope: Scope, root: &Path, destination: Destination) -> Result<Self, Failure> {
        let skills = root.join(destination.folder()).join("skills");
        let mut copy = Self {
            scope,
            destination,
            path: skills.join("latch").join(FILE),
            state: State::Missing,
            result: None,
            skills,
        };
        copy.state = copy.examine().map_err(|error| copy.failure(&error))?;
        Ok(copy)
    }

    fn folder(&self) -> PathBuf {
        self.skills.join("latch")
    }

    fn seal(&self) -> PathBuf {
        self.folder().join(SEAL)
    }

    fn failure(&self, error: &io::Error) -> Failure {
        Failure::new("skill", format!("{}: {error}", self.path.display()))
    }

    fn link(&self) -> Option<PathBuf> {
        if self.scope == Scope::Project
            && let Some(folder) = self.skills.parent().filter(|path| is_link(path))
        {
            return Some(folder.to_owned());
        }
        [
            self.skills.clone(),
            self.folder(),
            self.path.clone(),
            self.seal(),
        ]
        .into_iter()
        .find(|path| is_link(path))
    }

    /// Whether the seal describes these bytes.
    fn sealed(&self, bytes: &[u8]) -> io::Result<bool> {
        Ok(read(&self.seal())?
            .and_then(|text| serde_json::from_slice::<Seal>(&text).ok())
            .is_some_and(|seal| seal.sha256 == digest(bytes)))
    }

    fn examine(&self) -> io::Result<State> {
        if self.link().is_some() {
            return Ok(State::Linked);
        }
        let Some(bytes) = read(&self.path)? else {
            return Ok(State::Missing);
        };
        Ok(if bytes == SKILL.as_bytes() {
            State::Current
        } else if self.sealed(&bytes)? {
            State::Outdated
        } else {
            State::Modified
        })
    }

    fn check(&self, force: bool) -> Result<(), Failure> {
        let message = match self.state {
            State::Linked => format!(
                "{} is a symbolic link. Change the skill where it points, or remove the link",
                self.link().unwrap_or_else(|| self.path.clone()).display()
            ),
            State::Modified if !force => format!(
                "{} has changes that latch did not write. Use --force to discard them",
                self.path.display()
            ),
            _ => return Ok(()),
        };
        Err(Failure::new("skill_conflict", message))
    }

    fn install(&mut self) -> io::Result<()> {
        self.result = Some(match self.state {
            State::Missing => "installed",
            State::Current => "unchanged",
            _ => "updated",
        });
        fs::create_dir_all(self.folder())?;
        if self.state != State::Current {
            publish(&self.path, SKILL, 0o644, true)?;
        }
        // Written last: an interruption never makes an edited copy look like ours.
        if !self.sealed(SKILL.as_bytes())? {
            let seal = Seal {
                version: VERSION.into(),
                sha256: digest(SKILL.as_bytes()),
            };
            publish(&self.seal(), &format!("{}\n", json!(seal)), 0o644, true)?;
        }
        self.state = State::Current;
        Ok(())
    }

    fn remove(&mut self) -> io::Result<()> {
        self.result = Some(if self.state == State::Missing {
            "absent"
        } else {
            "removed"
        });
        for path in [self.path.clone(), self.seal()] {
            match fs::remove_file(path) {
                Err(error) if error.kind() != ErrorKind::NotFound => return Err(error),
                _ => (),
            }
        }
        // Keep the folder if it holds something else.
        match fs::remove_dir(self.folder()) {
            Err(error)
                if !matches!(
                    error.kind(),
                    ErrorKind::NotFound | ErrorKind::DirectoryNotEmpty
                ) =>
            {
                return Err(error);
            }
            _ => (),
        }
        self.state = State::Missing;
        Ok(())
    }

    fn text(&self) -> String {
        let agents = match self.destination {
            Destination::Claude => "Claude Code",
            Destination::Agents => "Codex, Kimi, OpenCode and others",
        };
        let place = match self.scope {
            Scope::User => "all projects",
            Scope::Project => "this project",
        };
        let state = match self.result {
            Some("installed") => "✓ installed",
            Some("updated") => "✓ updated",
            Some("unchanged") => "✓ already installed",
            Some("removed") => "✓ removed",
            Some(_) => "○ was not installed",
            None => match self.state {
                State::Missing => "○ not installed",
                State::Current => "● installed",
                State::Outdated => "▲ from another version. Install it again to update it",
                State::Modified => "▲ changed by someone else",
                State::Linked => "● symbolic link, managed somewhere else",
            },
        };
        format!(
            "  {agents}, {place}: {state}\n    {}\n",
            escape_controls(&self.path.to_string_lossy(), false)
        )
    }
}

pub fn home() -> Result<PathBuf, Failure> {
    env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .and_then(|path| path.canonicalize().ok())
        .ok_or_else(|| Failure::new("context", "Set HOME to an existing absolute directory"))
}

/// The repository around the current directory, or the directory itself.
/// `None` in the home, whose folders belong to the user scope.
fn current_project(home: &Path) -> Option<PathBuf> {
    let here = env::current_dir().ok()?.canonicalize().ok()?;
    project_from(&here, home, Uid::effective().as_raw()).map(Path::to_owned)
}

fn project_from<'a>(here: &'a Path, home: &Path, owner: u32) -> Option<&'a Path> {
    for path in here.ancestors().take_while(|path| *path != home) {
        let git = path.join(".git");
        let Ok(marker) = git.symlink_metadata() else {
            continue;
        };
        if marker.uid() != owner || !path.metadata().is_ok_and(|meta| meta.uid() == owner) {
            break;
        }
        if marker.is_symlink() {
            match git.metadata() {
                Ok(meta) if meta.uid() == owner => (),
                Err(error) if error.kind() == ErrorKind::NotFound => continue,
                _ => break,
            }
        }
        return Some(path);
    }
    (here != home).then_some(here)
}

pub fn project(directory: Option<&Path>, home: &Path) -> Result<PathBuf, Failure> {
    let Some(directory) = directory else {
        return current_project(home).ok_or_else(|| {
            Failure::new(
                "usage",
                "The home is not a project. Use --user, or --project DIR",
            )
        });
    };
    let path = directory
        .canonicalize()
        .map_err(|error| Failure::new("usage", format!("{}: {error}", directory.display())))?;
    if !path.is_dir() {
        return Err(Failure::new(
            "usage",
            format!("{} is not a directory", path.display()),
        ));
    }
    if path == home {
        return Err(Failure::new(
            "usage",
            "The home is not a project. Use --user instead",
        ));
    }
    Ok(path)
}

pub struct Report {
    pub project: Option<PathBuf>,
    pub copies: Vec<Copy>,
}

impl Report {
    pub fn json(&self) -> Value {
        let project = self.project.as_deref().map(Path::to_string_lossy);
        json!({"version": VERSION, "project": project, "copies": self.copies})
    }

    pub fn text(&self) -> String {
        let copies: String = self.copies.iter().map(Copy::text).collect();
        format!("\n{copies}")
    }
}

impl Action {
    pub fn run(&self) -> Result<Report, Failure> {
        match self {
            Self::Status { project } => status(project.as_deref()),
            Self::Install(change) => change.apply(Copy::install),
            Self::Remove(change) => change.apply(Copy::remove),
        }
    }
}

pub fn status(directory: Option<&Path>) -> Result<Report, Failure> {
    let home = home()?;
    let project = match directory {
        Some(path) => Some(project(Some(path), &home)?),
        None => current_project(&home),
    };
    let mut copies = Vec::new();
    for (scope, root) in [
        (Scope::User, Some(&home)),
        (Scope::Project, project.as_ref()),
    ] {
        if let Some(root) = root {
            for destination in Destination::ALL {
                copies.push(Copy::inspect(scope, root, destination)?);
            }
        }
    }
    Ok(Report { project, copies })
}

impl Change {
    fn apply(&self, action: fn(&mut Copy) -> io::Result<()>) -> Result<Report, Failure> {
        let home = home()?;
        let project = match &self.project {
            Some(directory) => Some(project(directory.as_deref(), &home)?),
            None => None,
        };
        let (scope, root) = match &project {
            Some(root) => (Scope::Project, root),
            None => (Scope::User, &home),
        };
        let mut destinations = self.destinations.clone();
        destinations.sort_unstable();
        destinations.dedup();
        // Check all of them first, so that a conflict changes nothing.
        let mut copies = Vec::new();
        for destination in destinations {
            let copy = Copy::inspect(scope, root, destination)?;
            copy.check(self.force)?;
            copies.push(copy);
        }
        for copy in &mut copies {
            action(copy).map_err(|error| copy.failure(&error))?;
        }
        Ok(Report { project, copies })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn project_discovery_requires_matching_owners() {
        let home = env::temp_dir().join(format!("latch-skill-{}", getrandom::u64().unwrap()));
        let repo = home.join("repo");
        let here = repo.join("src");
        fs::create_dir(&home).unwrap();
        fs::create_dir_all(&here).unwrap();
        fs::write(repo.join(".git"), "gitdir: elsewhere").unwrap();
        let owner = Uid::effective().as_raw();
        let owned = project_from(&here, &home, owner);
        let foreign = project_from(&here, &home, owner ^ 1);
        fs::remove_dir_all(&home).unwrap();

        assert_eq!(owned, Some(repo.as_path()));
        assert_eq!(foreign, Some(here.as_path()));
    }
}
