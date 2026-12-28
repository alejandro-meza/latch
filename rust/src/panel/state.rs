//! What the panel shows. Reading it never starts a daemon or writes a file.
use crate::{
    drive::{Listing, Session},
    rpc, skill,
    target::Target,
};
use serde_json::json;
use std::{
    env,
    path::PathBuf,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
    thread,
    time::Duration,
};

const REFRESH: Duration = Duration::from_secs(2);
/// A daemon that takes longer is shown as not responding.
const PATIENCE: Duration = Duration::from_secs(1);

pub struct Service {
    pub namespace: String,
    /// `None` when the daemon does not answer.
    pub sessions: Option<Vec<Session>>,
    pub outdated: bool,
}

#[derive(Default)]
pub struct Snapshot {
    pub services: Vec<Service>,
    pub project: Option<PathBuf>,
    pub copies: Vec<skill::Copy>,
    pub tmux: bool,
    /// What could not be read.
    pub problem: Option<String>,
}

impl Snapshot {
    pub fn sessions(&self) -> impl Iterator<Item = (&str, &Session)> {
        self.services.iter().flat_map(|service| {
            service
                .sessions
                .iter()
                .flatten()
                .map(|session| (service.namespace.as_str(), session))
        })
    }

    fn read(project: Option<&PathBuf>) -> Self {
        let mut snapshot = Self {
            tmux: has_tmux(),
            ..Self::default()
        };
        match Target::namespaces() {
            Ok(targets) => {
                snapshot.services = targets
                    .into_iter()
                    .filter_map(|(namespace, target)| service(namespace, &target))
                    .collect();
            }
            Err(message) => snapshot.problem = Some(message),
        }
        match skill::status(project.map(PathBuf::as_path)) {
            Ok(report) => {
                snapshot.project = report.project;
                snapshot.copies = report.copies;
            }
            Err(failure) => snapshot.problem = Some(failure.message),
        }
        snapshot
    }
}

fn service(namespace: String, target: &Target) -> Option<Service> {
    let stream = target.open().ok()??;
    let listing = rpc::exchange_within::<Listing>(stream, json!({"action":"list"}), PATIENCE);
    Some(Service {
        namespace,
        sessions: listing.ok().map(|listing| listing.sessions),
        outdated: target.outdated() == Some(true),
    })
}

fn has_tmux() -> bool {
    env::var_os("PATH").is_some_and(|path| {
        env::split_paths(&path).any(|directory| directory.join("tmux").is_file())
    })
}

struct Shared {
    snapshot: Arc<Snapshot>,
    project: Option<PathBuf>,
    /// Counts the reads that the panel asked for.
    version: u64,
}

/// Reads the state in the background: a slow daemon does not stop the keys.
#[derive(Clone)]
pub struct Watcher(Arc<Mutex<Shared>>);

impl Watcher {
    pub fn start() -> Self {
        let watcher = Self(Arc::new(Mutex::new(Shared {
            snapshot: Arc::new(Snapshot::read(None)),
            project: None,
            version: 0,
        })));
        let background = watcher.clone();
        thread::spawn(move || {
            loop {
                thread::sleep(REFRESH);
                background.read(false);
            }
        });
        watcher
    }

    fn lock(&self) -> MutexGuard<'_, Shared> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn read(&self, asked: bool) {
        let (project, version) = {
            let mut shared = self.lock();
            shared.version += u64::from(asked);
            (shared.project.clone(), shared.version)
        };
        let snapshot = Arc::new(Snapshot::read(project.as_ref()));
        let mut shared = self.lock();
        // Something changed after a background read began: its result is old.
        if shared.version == version {
            shared.snapshot = snapshot;
        }
    }

    pub fn current(&self) -> Arc<Snapshot> {
        Arc::clone(&self.lock().snapshot)
    }

    /// Read again now, after changing something.
    pub fn refresh(&self) {
        self.read(true);
    }

    pub fn show_project(&self, project: PathBuf) {
        self.lock().project = Some(project);
        self.refresh();
    }
}
