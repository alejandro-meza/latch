//! The screens. Each one builds its view again after every key or tick.
use super::{
    state::{Service, Snapshot, Watcher},
    terminal::{Cursor, Line, Row, Step, Style, Terminal, View, line},
};
use crate::{
    attach,
    drive::Session,
    language::{self, Texts},
    logo,
    skill::{self, Copy, Destination, Scope, State},
    target::Target,
};
use serde_json::Value;
use std::{
    env,
    ffi::OsStr,
    io,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use unicode_width::UnicodeWidthStr;

#[derive(Clone, Copy, PartialEq)]
enum Main {
    Sessions,
    Skill,
    Service,
    Language,
    Exit,
}

#[derive(Clone, PartialEq)]
enum Pick<T> {
    Item(T),
    Other,
    Back,
}

#[derive(Clone, Copy, PartialEq)]
enum Act {
    Join,
    Watch,
    Install,
    Remove,
    Close,
    Back,
}

struct App {
    terminal: Terminal,
    watcher: Watcher,
    texts: Texts,
    notice: Vec<(&'static str, String)>,
}

/// Return the signal that ended the panel, if any.
pub fn open() -> Result<Option<u8>, String> {
    skill::home().map_err(|failure| failure.message)?;
    let watcher = Watcher::start();
    let terminal = Terminal::open().map_err(|error| error.to_string())?;
    let mut app = App {
        terminal,
        watcher,
        texts: Texts::load(language::current()),
        notice: Vec::new(),
    };
    app.main().map_err(|error| error.to_string())?;
    Ok(app.terminal.signal())
}

fn tint(kind: &str) -> Style {
    match kind {
        "good" | "done" => Style::GOOD,
        "warning" => Style::WARNING,
        "error" => Style::ERROR,
        _ => Style::IDLE,
    }
}

fn item<K>(key: K, label: impl Into<String>, value: impl Into<String>, style: Style) -> Row<K> {
    Row::Item {
        key,
        label: label.into(),
        value: value.into(),
        style,
    }
}

/// Write a path below the home as `~`.
fn short(path: &Path) -> String {
    match skill::home().ok().and_then(|home| {
        path.strip_prefix(home)
            .ok()
            .map(|rest| Path::new("~").join(rest))
    }) {
        Some(short) => short.display().to_string(),
        None => path.display().to_string(),
    }
}

fn installed(copies: &[Copy]) -> impl Iterator<Item = &Copy> {
    copies.iter().filter(|copy| copy.state != State::Missing)
}

impl App {
    fn agents(&self, destination: Destination) -> String {
        match destination {
            Destination::Claude => self.texts.get("skill.claude"),
            Destination::Agents => self.texts.get("skill.agents"),
        }
    }

    // Main screen

    fn main(&mut self) -> io::Result<()> {
        let first_use = installed(&self.watcher.current().copies).next().is_none();
        let start = if first_use {
            Main::Skill
        } else {
            Main::Sessions
        };
        let mut cursor = Cursor::at(Some(start));
        loop {
            let view = self.main_view(&self.watcher.current());
            let choice = match self.terminal.step(&view, &mut cursor)? {
                Step::Again => continue,
                Step::Back => return Ok(()),
                Step::Chosen(choice) => choice,
            };
            self.notice.clear();
            match choice {
                Main::Sessions => self.sessions()?,
                Main::Skill => self.skill()?,
                Main::Service => self.services()?,
                Main::Language => self.language()?,
                Main::Exit => return Ok(()),
            }
            if self.terminal.signal().is_some() {
                return Ok(());
            }
        }
    }

    fn main_view(&self, now: &Snapshot) -> View<Main> {
        let texts = &self.texts;
        let count = now.sessions().filter(|(_, session)| session.alive).count();
        let sessions = if count == 0 {
            texts.get("sessions.none")
        } else {
            texts.count("sessions.running", count)
        };
        let (skill, skill_style) = self.skill_summary(now);
        let (service, service_style) = if now.services.iter().any(|service| service.outdated) {
            (texts.get("service.outdated"), Style::WARNING)
        } else if now
            .services
            .iter()
            .any(|service| service.sessions.is_none())
        {
            (texts.get("service.silent"), Style::WARNING)
        } else if now.services.is_empty() {
            (texts.get("service.stopped"), Style::IDLE)
        } else {
            (texts.get("service.active"), Style::IDLE)
        };
        View {
            header: self.header(now),
            title: texts.get("main.title"),
            hint: self.hint("main.hint"),
            rows: vec![
                item(
                    Main::Sessions,
                    texts.get("main.sessions"),
                    sessions,
                    Style::IDLE,
                ),
                item(Main::Skill, texts.get("main.skill"), skill, skill_style),
                item(
                    Main::Service,
                    texts.get("main.service"),
                    service,
                    service_style,
                ),
                Row::Divider(String::new()),
                item(
                    Main::Language,
                    "Idioma / Language",
                    texts.get("language.name"),
                    Style::IDLE,
                ),
                item(Main::Exit, texts.get("main.exit"), "", Style::PLAIN),
            ],
        }
    }

    fn hint(&self, key: &str) -> String {
        self.texts
            .fill(key, &[("arrows", self.terminal.symbol("arrows"))])
    }

    fn skill_summary(&self, now: &Snapshot) -> (String, Style) {
        let texts = &self.texts;
        if now.copies.iter().any(|copy| copy.state == State::Outdated) {
            return (texts.get("skill.outdated"), Style::WARNING);
        }
        let has = |scope| installed(&now.copies).any(|copy| copy.scope == scope);
        if has(Scope::User) {
            (texts.get("skill.user"), Style::IDLE)
        } else if has(Scope::Project) {
            (texts.get("skill.project"), Style::IDLE)
        } else {
            (texts.get("skill.missing"), Style::WARNING)
        }
    }

    /// What the person should know first, and why.
    fn status(&self, now: &Snapshot) -> (&'static str, String, Vec<String>) {
        let texts = &self.texts;
        let mut reasons = Vec::new();
        if let Some(problem) = &now.problem {
            reasons.push(("status.problem", problem.clone()));
        }
        if now.services.iter().any(|service| service.outdated) {
            reasons.push(("status.restart", texts.get("reason.restart")));
        }
        if now.copies.iter().any(|copy| copy.state == State::Outdated) {
            reasons.push(("status.update", texts.get("reason.update")));
        }
        if !now.tmux {
            reasons.push(("status.limited", texts.get("reason.tmux")));
        }
        let (kind, title) = match reasons.first() {
            Some((title, _)) => ("warning", texts.get(title)),
            None if installed(&now.copies).next().is_none() => {
                reasons.push(("", texts.get("reason.skill")));
                ("idle", texts.get("status.almost"))
            }
            None => ("good", texts.get("status.ready")),
        };
        let mut lines: Vec<String> = reasons.into_iter().map(|(_, reason)| reason).collect();
        if kind == "good" {
            let count = now.sessions().filter(|(_, session)| session.alive).count();
            lines.push(if count == 0 {
                texts.get("reason.no-sessions")
            } else {
                texts.count("reason.sessions", count)
            });
            let mut names: Vec<String> = installed(&now.copies)
                .map(|copy| self.agents(copy.destination))
                .collect();
            names.sort();
            names.dedup();
            lines.push(texts.fill("reason.installed", &[("agents", &names.join(", "))]));
        }
        (kind, title, lines)
    }

    fn header(&self, now: &Snapshot) -> Vec<Line> {
        let (kind, title, reasons) = self.status(now);
        let title = format!("{} {title}", self.terminal.symbol(kind));
        let version = concat!("latch ", env!("CARGO_PKG_VERSION"));
        let logo = logo();
        let width = self.terminal.width();
        let beside = logo::WIDTH + 4;
        let mut lines = vec![Line::new()];
        if width >= beside + 32 {
            let mut text = vec![vec![
                (tint(kind).bold(), title),
                (Style::IDLE, format!("  {version}")),
            ]];
            for reason in &reasons {
                text.extend(
                    self.terminal
                        .wrap(Style::PLAIN, reason, beside)
                        .into_iter()
                        .map(|mut wrapped| {
                            for (_, text) in &mut wrapped {
                                *text = format!("  {}", text.trim_start());
                            }
                            wrapped
                        }),
                );
            }
            for row in 0..logo.len().max(text.len()) {
                let mut row_line = vec![(Style::PLAIN, " ".to_owned())];
                match logo.get(row) {
                    Some(art) => {
                        row_line.extend(art.iter().cloned());
                        row_line
                            .push((Style::PLAIN, " ".repeat(logo::WIDTH - line_width(art) + 3)));
                    }
                    None => row_line.push((Style::PLAIN, " ".repeat(beside - 1))),
                }
                row_line.extend(text.get(row).cloned().unwrap_or_default());
                lines.push(row_line);
            }
        } else {
            if width > logo::WIDTH {
                lines.extend(logo.into_iter().map(|mut art| {
                    art.insert(0, (Style::PLAIN, " ".into()));
                    art
                }));
            }
            lines.extend(self.terminal.wrap(tint(kind).bold(), &title, 1));
            lines.extend(self.terminal.wrap(Style::IDLE, version, 3));
            for reason in &reasons {
                lines.extend(self.terminal.wrap(Style::PLAIN, reason, 3));
            }
        }
        lines.push(Line::new());
        lines.extend(self.notices());
        lines
    }

    fn notices(&self) -> Vec<Line> {
        let mut lines = Vec::new();
        for (kind, message) in &self.notice {
            let message = format!("{} {message}", self.terminal.symbol(kind));
            lines.extend(self.terminal.wrap(tint(kind), &message, 1));
        }
        if !lines.is_empty() {
            lines.push(Line::new());
        }
        lines
    }

    /// Title and explanation of a secondary screen, with the last result.
    fn heading(&self, title: &str, details: &[String]) -> Vec<Line> {
        let mut lines = vec![Line::new()];
        lines.extend(self.terminal.wrap(Style::PLAIN.bold(), title, 1));
        for detail in details {
            lines.extend(self.terminal.wrap(Style::IDLE, detail, 1));
        }
        lines.push(Line::new());
        lines.extend(self.notices());
        lines
    }

    // Actions

    /// Run a public command, as a person would, and read the state again.
    fn latch(
        &mut self,
        args: &[impl AsRef<OsStr>],
        done: impl Fn(&Value) -> String,
    ) -> io::Result<bool> {
        let working = self.texts.get("action.working");
        self.terminal
            .say(vec![Line::new(), line(Style::IDLE, format!(" {working}"))])?;
        // Still this program after an update replaces its file.
        let output = Command::new("/proc/self/exe")
            .arg("--json")
            .args(args)
            .env_remove("LATCH_RS_SOCKET")
            .env_remove("LATCH_AGENT")
            .stdin(Stdio::null())
            .stderr(Stdio::piped())
            .output();
        let result = output
            .map_err(|error| error.to_string())
            .and_then(|output| {
                let reply: Value = serde_json::from_slice(&output.stdout).unwrap_or_default();
                if output.status.success() {
                    return Ok(reply);
                }
                Err(reply["message"].as_str().map_or_else(
                    || {
                        let error = String::from_utf8_lossy(&output.stderr);
                        format!("{} {}", output.status, error.trim())
                    },
                    str::to_owned,
                ))
            });
        self.watcher.refresh();
        self.terminal.discard_keys()?;
        let ok = result.is_ok();
        self.notice = match result {
            Ok(reply) => vec![("done", done(&reply))],
            Err(message) => {
                let command = args
                    .iter()
                    .map(|arg| arg.as_ref().to_string_lossy())
                    .collect::<Vec<_>>()
                    .join(" ");
                self.failure(&message, &command)
            }
        };
        Ok(ok)
    }

    fn failure(&self, message: &str, command: &str) -> Vec<(&'static str, String)> {
        let command = format!("latch {command}");
        vec![
            (
                "error",
                self.texts.fill("action.failed", &[("command", &command)]),
            ),
            ("error", message.to_owned()),
        ]
    }

    /// Ask before something that cannot be undone. The cursor starts on cancel.
    fn confirm(&mut self, title: &str, details: &[String], action: &str) -> io::Result<bool> {
        self.notice.clear();
        let mut cursor = Cursor::at(Some(false));
        loop {
            let view = View {
                header: self.heading(title, details),
                title: self.texts.get("confirm.title"),
                hint: self.hint("menu.hint"),
                rows: vec![
                    item(false, self.texts.get("confirm.cancel"), "", Style::PLAIN),
                    item(true, action, "", Style::PLAIN),
                ],
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Back => return Ok(false),
                Step::Chosen(answer) => return Ok(answer),
            }
        }
    }

    // Sessions

    fn sessions(&mut self) -> io::Result<()> {
        let mut cursor = Cursor::at(None);
        loop {
            let now = self.watcher.current();
            let texts = &self.texts;
            let mut rows: Vec<_> = now
                .sessions()
                .map(|(namespace, session)| {
                    let mut value = format!("{namespace} · {}", session.backend);
                    if !session.alive {
                        value = format!("{value} · {}", texts.get("session.ended"));
                    }
                    let key = Pick::Item((namespace.to_owned(), session.id.clone()));
                    item(key, session.command.as_str(), value, Style::IDLE)
                })
                .collect();
            let detail = if rows.is_empty() {
                texts.get("sessions.empty")
            } else {
                rows.push(Row::Divider(String::new()));
                texts.get("sessions.help")
            };
            rows.push(item(Pick::Back, texts.get("menu.back"), "", Style::PLAIN));
            let view = View {
                header: self.heading(&texts.get("main.sessions"), &[detail]),
                title: texts.get("sessions.title"),
                hint: self.hint("menu.hint"),
                rows,
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Chosen(Pick::Item((namespace, id))) => {
                    self.notice.clear();
                    self.session(&namespace, &id)?;
                }
                Step::Back | Step::Chosen(_) => {
                    self.notice.clear();
                    return Ok(());
                }
            }
        }
    }

    fn session(&mut self, namespace: &str, id: &str) -> io::Result<()> {
        let mut cursor = Cursor::at(None);
        loop {
            let now = self.watcher.current();
            let texts = &self.texts;
            let Some(session) = now
                .sessions()
                .find(|(name, session)| *name == namespace && session.id == id)
                .map(|(_, session)| session)
            else {
                if self.notice.is_empty() {
                    self.notice = vec![("warning", texts.fill("session.gone", &[("id", id)]))];
                }
                return Ok(());
            };
            let tmux = session.backend == "tmux";
            let mut rows = Vec::new();
            if tmux {
                rows.push(item(Act::Join, texts.get("session.join"), "", Style::PLAIN));
                rows.push(item(
                    Act::Watch,
                    texts.get("session.watch"),
                    "",
                    Style::PLAIN,
                ));
            }
            rows.push(item(
                Act::Close,
                texts.get("session.close"),
                "",
                Style::PLAIN,
            ));
            rows.push(Row::Divider(String::new()));
            rows.push(item(Act::Back, texts.get("menu.back"), "", Style::PLAIN));
            let state = if session.alive {
                "session.alive"
            } else {
                "session.ended"
            };
            let details = [
                format!(
                    "{id} · {namespace} · {} · {}",
                    session.backend,
                    texts.get(state)
                ),
                texts.get(if tmux { "session.leave" } else { "session.pty" }),
            ];
            let view = View {
                header: self.heading(&session.command, &details),
                title: texts.get("main.title"),
                hint: self.hint("menu.hint"),
                rows,
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Chosen(Act::Join) => self.attach(namespace, id, false)?,
                Step::Chosen(Act::Watch) => self.attach(namespace, id, true)?,
                Step::Chosen(Act::Close) => {
                    if self.close(namespace, session)? {
                        return Ok(());
                    }
                }
                Step::Back | Step::Chosen(_) => {
                    self.notice.clear();
                    return Ok(());
                }
            }
        }
    }

    fn close(&mut self, namespace: &str, session: &Session) -> io::Result<bool> {
        let sure = self.confirm(
            &self.texts.fill("close.title", &[("id", &session.id)]),
            &[session.command.clone(), self.texts.get("close.warning")],
            &self.texts.get("session.close"),
        )?;
        if !sure {
            return Ok(false);
        }
        let done = self.texts.fill("close.done", &[("id", &session.id)]);
        self.latch(&["--agent", namespace, "kill", &session.id], |_| {
            done.clone()
        })
    }

    /// Lend the terminal to the same client that `latch attach` executes.
    fn attach(&mut self, namespace: &str, id: &str, read_only: bool) -> io::Result<()> {
        self.notice.clear();
        let result = Target::managed(namespace)
            .map_err(|message| crate::Failure::new("target", message))
            .and_then(|target| attach::command(&target, id, read_only))
            .and_then(|mut command| {
                self.terminal.suspend();
                command
                    .status()
                    .map_err(|error| attach::cannot_execute(&error))
            });
        self.terminal.resume()?;
        self.watcher.refresh();
        let flag = if read_only { " --read-only" } else { "" };
        let command = format!("--agent {namespace} attach {id}{flag}");
        self.notice = match result {
            Ok(status) if status.success() => {
                vec![("done", self.texts.get("session.returned"))]
            }
            Ok(status) => self.failure(&status.to_string(), &command),
            Err(failure) => self.failure(&failure.message, &command),
        };
        Ok(())
    }

    // Skill

    fn skill(&mut self) -> io::Result<()> {
        let mut cursor = Cursor::at(None);
        loop {
            let now = self.watcher.current();
            let texts = &self.texts;
            let mut rows = vec![Row::Divider(texts.get("skill.scope.user"))];
            let mut scope = Scope::User;
            for copy in &now.copies {
                if copy.scope != scope {
                    scope = copy.scope;
                    let project = now.project.as_deref().map(short).unwrap_or_default();
                    rows.push(Row::Divider(
                        texts.fill("skill.scope.project", &[("path", &project)]),
                    ));
                }
                let (kind, state) = match copy.state {
                    State::Missing => ("idle", "state.missing"),
                    State::Current => ("done", "state.current"),
                    State::Outdated => ("warning", "state.outdated"),
                    State::Modified => ("warning", "state.modified"),
                    State::Linked => ("idle", "state.linked"),
                };
                let value = format!("{} {}", self.terminal.symbol(kind), texts.get(state));
                rows.push(item(
                    Pick::Item((copy.scope, copy.destination)),
                    self.agents(copy.destination),
                    value,
                    tint(kind),
                ));
            }
            rows.push(Row::Divider(String::new()));
            rows.push(item(
                Pick::Other,
                texts.get("skill.other"),
                "",
                Style::PLAIN,
            ));
            rows.push(item(Pick::Back, texts.get("menu.back"), "", Style::PLAIN));
            let view = View {
                header: self.heading(&texts.get("main.skill"), &[texts.get("skill.help")]),
                title: texts.get("skill.title"),
                hint: self.hint("menu.hint"),
                rows,
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Chosen(Pick::Item((scope, destination))) => {
                    let found = now
                        .copies
                        .iter()
                        .find(|copy| copy.scope == scope && copy.destination == destination);
                    let project = now.project.as_deref();
                    match found {
                        Some(copy) if copy.state == State::Missing => {
                            self.change("install", copy, project, false)?;
                        }
                        Some(copy) => self.copy(copy, project)?,
                        None => (),
                    }
                }
                Step::Chosen(Pick::Other) => self.other_project()?,
                Step::Back | Step::Chosen(Pick::Back) => {
                    self.notice.clear();
                    return Ok(());
                }
            }
        }
    }

    /// What can be done with a copy that exists.
    fn copy(&mut self, copy: &Copy, project: Option<&Path>) -> io::Result<()> {
        self.notice.clear();
        let mut cursor = Cursor::at(None);
        let (action, help) = match copy.state {
            State::Outdated => (Some("copy.update"), "copy.outdated"),
            State::Modified => (Some("copy.replace"), "copy.modified"),
            State::Linked => (None, "copy.linked"),
            _ => (None, "copy.current"),
        };
        loop {
            let texts = &self.texts;
            let mut rows = Vec::new();
            if let Some(action) = action {
                rows.push(item(Act::Install, texts.get(action), "", Style::PLAIN));
            }
            if copy.state != State::Linked {
                rows.push(item(
                    Act::Remove,
                    texts.get("copy.remove"),
                    "",
                    Style::PLAIN,
                ));
            }
            rows.push(item(Act::Back, texts.get("menu.back"), "", Style::PLAIN));
            let view = View {
                header: self.heading(
                    &self.agents(copy.destination),
                    &[short(&copy.path), texts.get(help)],
                ),
                title: texts.get("main.title"),
                hint: self.hint("menu.hint"),
                rows,
            };
            let action = match self.terminal.step(&view, &mut cursor)? {
                Step::Again => continue,
                Step::Chosen(Act::Install) => "install",
                Step::Chosen(Act::Remove) => "remove",
                Step::Back | Step::Chosen(_) => return Ok(()),
            };
            let force = copy.state == State::Modified;
            if force {
                let label = self.texts.get(if action == "install" {
                    "copy.replace"
                } else {
                    "copy.remove"
                });
                let details = [short(&copy.path), self.texts.get("copy.lost")];
                if !self.confirm(&label, &details, &label)? {
                    continue;
                }
            }
            return self.change(action, copy, project, force);
        }
    }

    fn change(
        &mut self,
        action: &str,
        copy: &Copy,
        project: Option<&Path>,
        force: bool,
    ) -> io::Result<()> {
        let destination = match copy.destination {
            Destination::Claude => "claude",
            Destination::Agents => "agents",
        };
        let mut args = ["skill", action, destination].map(OsStr::new).to_vec();
        match (copy.scope, project) {
            (Scope::Project, Some(path)) => {
                args.extend([OsStr::new("--project"), path.as_os_str()])
            }
            _ => args.push(OsStr::new("--user")),
        }
        if force {
            args.push(OsStr::new("--force"));
        }
        let done = self.texts.fill(
            if action == "install" {
                "copy.installed"
            } else {
                "copy.removed"
            },
            &[
                ("agents", &self.agents(copy.destination)),
                ("path", &short(&copy.path)),
            ],
        );
        self.latch(&args, |_| done.clone())?;
        Ok(())
    }

    fn other_project(&mut self) -> io::Result<()> {
        self.notice.clear();
        let header = self.heading(
            &self.texts.get("skill.other"),
            &[self.texts.get("project.help")],
        );
        let missing = self.texts.get("project.missing");
        let answer = self
            .terminal
            .input(&header, &self.texts.get("project.prompt"), |text| {
                skill::project(Some(&expand(text)), &skill::home().unwrap_or_default())
                    .map(|_| ())
                    .map_err(|_| missing.clone())
            })?;
        if let Some(text) = answer
            && let Ok(path) =
                skill::project(Some(&expand(&text)), &skill::home().unwrap_or_default())
        {
            self.watcher.show_project(path);
        }
        Ok(())
    }

    // Service

    fn services(&mut self) -> io::Result<()> {
        let mut cursor = Cursor::at(None);
        loop {
            let now = self.watcher.current();
            let texts = &self.texts;
            let mut rows: Vec<_> = now
                .services
                .iter()
                .map(|service| {
                    let (value, style) = self.service_state(service);
                    let key = Pick::Item(service.namespace.clone());
                    item(key, service.namespace.as_str(), value, style)
                })
                .collect();
            let mut details = vec![texts.get("service.help")];
            if rows.is_empty() {
                details.push(texts.get("service.none"));
            } else {
                rows.push(Row::Divider(String::new()));
            }
            if now.services.iter().any(|service| service.outdated) {
                details.push(texts.get("service.old"));
            }
            rows.push(item(Pick::Back, texts.get("menu.back"), "", Style::PLAIN));
            let view = View {
                header: self.heading(&texts.get("main.service"), &details),
                title: texts.get("service.title"),
                hint: self.hint("menu.hint"),
                rows,
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Chosen(Pick::Item(namespace)) => {
                    let count = now
                        .services
                        .iter()
                        .find(|service| service.namespace == namespace)
                        .and_then(|service| service.sessions.as_ref())
                        .map_or(0, Vec::len);
                    self.stop(&namespace, count)?;
                }
                Step::Back | Step::Chosen(_) => {
                    self.notice.clear();
                    return Ok(());
                }
            }
        }
    }

    fn service_state(&self, service: &Service) -> (String, Style) {
        let Some(sessions) = &service.sessions else {
            return (self.texts.get("service.silent"), Style::WARNING);
        };
        let count = self.texts.count("sessions.open", sessions.len());
        if service.outdated {
            let outdated = self.texts.get("service.outdated");
            return (format!("{count} · {outdated}"), Style::WARNING);
        }
        (count, Style::IDLE)
    }

    fn stop(&mut self, namespace: &str, count: usize) -> io::Result<()> {
        let warning = if count == 0 {
            self.texts.get("stop.empty")
        } else {
            self.texts.count("stop.sessions", count)
        };
        let title = self.texts.fill("stop.title", &[("name", namespace)]);
        let action = self.texts.get("stop.action");
        let details = [warning, self.texts.get("stop.next")];
        if self.confirm(&title, &details, &action)? {
            let done = self.texts.fill("stop.done", &[("name", namespace)]);
            self.latch(&["--agent", namespace, "daemon", "stop"], |_| done.clone())?;
        }
        Ok(())
    }

    // Language

    fn language(&mut self) -> io::Result<()> {
        let mut cursor = Cursor::at(Some(self.texts.code));
        loop {
            let view = View {
                header: self.heading("Idioma / Language", &[self.texts.get("language.help")]),
                title: self.texts.get("language.title"),
                hint: self.hint("menu.hint"),
                rows: language::available()
                    .into_iter()
                    .map(|(code, name)| item(code, name, "", Style::PLAIN))
                    .collect(),
            };
            match self.terminal.step(&view, &mut cursor)? {
                Step::Again => (),
                Step::Back => return Ok(()),
                Step::Chosen(code) => {
                    let texts = Texts::load(code);
                    let done = texts.get("language.done");
                    if self.latch(&["language", code], |_| done.clone())? {
                        self.texts = texts;
                    }
                    return Ok(());
                }
            }
        }
    }
}

fn expand(text: &str) -> PathBuf {
    let text = text.trim();
    let home = || env::var_os("HOME").map(PathBuf::from).unwrap_or_default();
    match text.strip_prefix('~') {
        Some("") => home(),
        Some(rest) if rest.starts_with('/') => home().join(rest.trim_start_matches('/')),
        _ => PathBuf::from(text),
    }
}

fn line_width(line: &Line) -> usize {
    line.iter().map(|(_, text)| text.width()).sum()
}

/// The exported logo, without the blank line that its font leaves at the bottom.
fn logo() -> Vec<Line> {
    logo::LINES
        .iter()
        .filter(|spans| spans.iter().any(|span| !span.text.trim().is_empty()))
        .map(|spans| {
            spans
                .iter()
                .map(|span| (Style::rgb(span.rgb).bold(), span.text.to_owned()))
                .collect()
        })
        .collect()
}
