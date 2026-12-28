//! Draw one-column menus and read keys. The terminal is always given back.
use crate::text::escape_controls;
use crossterm::{
    cursor::{Hide, MoveTo, Show},
    event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers},
    execute, queue,
    style::{Attribute, Color, Print, ResetColor, SetAttribute, SetForegroundColor},
    terminal::{
        Clear, ClearType, EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode,
        enable_raw_mode, size,
    },
};
use std::{
    env,
    io::{self, Write, stdout},
    panic,
    sync::{
        Arc,
        atomic::{AtomicUsize, Ordering},
    },
    time::Duration,
};
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};

/// How often a waiting screen looks for changes and signals.
const TICK: Duration = Duration::from_millis(200);

type Rgb = (u8, u8, u8);

#[derive(Clone, Copy, Default, PartialEq)]
pub struct Style {
    color: Option<Rgb>,
    bold: bool,
}

impl Style {
    pub const PLAIN: Self = Self::new(None);
    /// Mid tones: readable on light and on dark backgrounds.
    pub const ACCENT: Self = Self::new(Some((0x8b, 0x5c, 0xf6)));
    pub const GOOD: Self = Self::new(Some((0x0d, 0x94, 0x88)));
    pub const WARNING: Self = Self::new(Some((0xc2, 0x70, 0x0a)));
    pub const ERROR: Self = Self::new(Some((0xe5, 0x48, 0x4d)));
    pub const IDLE: Self = Self::new(Some((0x7a, 0x82, 0x8e)));

    const fn new(color: Option<Rgb>) -> Self {
        Self { color, bold: false }
    }

    pub const fn rgb(color: Rgb) -> Self {
        Self::new(Some(color))
    }

    pub const fn bold(mut self) -> Self {
        self.bold = true;
        self
    }
}

pub type Line = Vec<(Style, String)>;

pub fn line(style: Style, text: impl Into<String>) -> Line {
    vec![(style, text.into())]
}

pub enum Row<K> {
    Item {
        key: K,
        label: String,
        value: String,
        style: Style,
    },
    Divider(String),
}

pub struct View<K> {
    pub header: Vec<Line>,
    pub title: String,
    pub hint: String,
    pub rows: Vec<Row<K>>,
}

pub enum Step<K> {
    Chosen(K),
    Back,
    /// Nothing was chosen. Build the view again: the state may have changed.
    Again,
}

/// The cursor of a menu. It follows its option when the list changes.
pub struct Cursor<K> {
    pub key: Option<K>,
    index: usize,
}

impl<K> Cursor<K> {
    pub fn at(key: Option<K>) -> Self {
        Self { key, index: 0 }
    }
}

pub struct Terminal {
    utf8: bool,
    symbols: bool,
    color: bool,
    truecolor: bool,
    received: Arc<AtomicUsize>,
    drawn: Option<(Vec<Line>, (u16, u16))>,
}

fn restore() {
    let _ = execute!(stdout(), ResetColor, Show, LeaveAlternateScreen);
    let _ = disable_raw_mode();
}

impl Drop for Terminal {
    fn drop(&mut self) {
        restore();
    }
}

impl Terminal {
    pub fn open() -> io::Result<Self> {
        let received = Arc::new(AtomicUsize::new(0));
        for signal in [
            signal_hook::consts::SIGTERM,
            signal_hook::consts::SIGHUP,
            signal_hook::consts::SIGINT,
        ] {
            signal_hook::flag::register_usize(
                signal,
                Arc::clone(&received),
                usize::try_from(signal).expect("signal numbers are positive"),
            )?;
        }
        // Otherwise the message of a panic is lost with the alternate screen.
        let report = panic::take_hook();
        panic::set_hook(Box::new(move |info| {
            restore();
            report(info);
        }));
        let locale = ["LC_ALL", "LC_CTYPE", "LANG"]
            .into_iter()
            .filter_map(env::var_os)
            .find(|value| !value.is_empty())
            .unwrap_or_default()
            .to_string_lossy()
            .to_lowercase();
        let utf8 = locale.contains("utf-8") || locale.contains("utf8");
        let mut terminal = Self {
            utf8,
            // The console font of Linux lacks most of the symbols.
            symbols: utf8 && env::var_os("TERM").is_none_or(|term| term != "linux"),
            color: env::var_os("NO_COLOR").is_none_or(|value| value.is_empty()),
            truecolor: env::var("COLORTERM")
                .is_ok_and(|value| matches!(value.as_str(), "truecolor" | "24bit")),
            received,
            drawn: None,
        };
        terminal.resume()?;
        Ok(terminal)
    }

    /// Lend the terminal to another program.
    pub fn suspend(&mut self) {
        restore();
    }

    pub fn resume(&mut self) -> io::Result<()> {
        enable_raw_mode()?;
        execute!(stdout(), EnterAlternateScreen, Hide)?;
        self.drawn = None;
        self.discard_keys()
    }

    /// Forget what was typed while no screen was asking.
    pub fn discard_keys(&self) -> io::Result<()> {
        while event::poll(Duration::ZERO)? {
            event::read()?;
        }
        Ok(())
    }

    /// The signal that asked the panel to end.
    pub fn signal(&self) -> Option<u8> {
        match self.received.load(Ordering::Relaxed) {
            0 => None,
            signal => u8::try_from(signal).ok(),
        }
    }

    /// Columns that a line can use.
    pub fn width(&self) -> usize {
        size().map_or(80, |(columns, _)| usize::from(columns).max(12)) - 1
    }

    pub fn symbol(&self, name: &str) -> &'static str {
        let (symbol, plain) = match name {
            "pointer" => ("❯", ">"),
            "good" => ("●", "*"),
            "warning" => ("▲", "!"),
            "idle" => ("○", "o"),
            "done" => ("✓", "+"),
            "error" => ("✕", "x"),
            "arrows" => ("↑↓", "Up/Down"),
            "more" => ("⋯", "..."),
            _ => ("─", "-"),
        };
        if self.symbols { symbol } else { plain }
    }

    /// Make text safe to print: programs choose part of it.
    fn printable(&self, text: &str) -> String {
        let text = escape_controls(text, false);
        if self.utf8 {
            return text.into_owned();
        }
        let mut out = String::new();
        for c in text.chars() {
            if c.is_ascii() {
                out.push(c);
            } else {
                out.push_str(match c {
                    'á' => "a",
                    'é' => "e",
                    'í' => "i",
                    'ó' => "o",
                    'ú' | 'ü' => "u",
                    'ñ' => "n",
                    'Á' => "A",
                    'É' => "E",
                    'Í' => "I",
                    'Ó' => "O",
                    'Ú' => "U",
                    'Ñ' => "N",
                    '¿' | '¡' => "",
                    '·' => "-",
                    '…' => "...",
                    '’' => "'",
                    _ => "?",
                });
            }
        }
        out
    }

    /// Split a paragraph into lines that fit, without losing any text.
    pub fn wrap(&self, style: Style, text: &str, indent: usize) -> Vec<Line> {
        let width = self.width().saturating_sub(indent).max(4);
        wrap(&self.printable(text), width)
            .into_iter()
            .map(|text| line(style, " ".repeat(indent) + &text))
            .collect()
    }

    /// Draw the view and handle one event.
    pub fn step<K: Clone + PartialEq>(
        &mut self,
        view: &View<K>,
        cursor: &mut Cursor<K>,
    ) -> io::Result<Step<K>> {
        let items: Vec<&K> = view
            .rows
            .iter()
            .filter_map(|row| match row {
                Row::Item { key, .. } => Some(key),
                Row::Divider(_) => None,
            })
            .collect();
        cursor.index = cursor
            .key
            .as_ref()
            .and_then(|key| items.iter().position(|item| *item == key))
            .unwrap_or_else(|| cursor.index.min(items.len().saturating_sub(1)));
        cursor.key = items.get(cursor.index).map(|key| (*key).clone());
        self.draw(view, cursor.index)?;
        let Some(key) = self.key()? else {
            return Ok(if self.signal().is_some() {
                Step::Back
            } else {
                Step::Again
            });
        };
        let last = items.len().saturating_sub(1);
        let index = match key.code {
            _ if is_back(&key) => return Ok(Step::Back),
            KeyCode::Enter => {
                return Ok(cursor.key.clone().map_or(Step::Again, Step::Chosen));
            }
            KeyCode::Up if cursor.index == 0 => last,
            KeyCode::Up => cursor.index - 1,
            KeyCode::Down if cursor.index == last => 0,
            KeyCode::Down => cursor.index + 1,
            KeyCode::Home | KeyCode::PageUp => 0,
            KeyCode::End | KeyCode::PageDown => last,
            _ => cursor.index,
        };
        cursor.index = index;
        cursor.key = items.get(index).map(|key| (*key).clone());
        Ok(Step::Again)
    }

    fn key(&self) -> io::Result<Option<KeyEvent>> {
        if self.signal().is_some() || !event::poll(TICK)? {
            return Ok(None);
        }
        Ok(match event::read()? {
            Event::Key(key) if key.kind != KeyEventKind::Release => Some(key),
            _ => None,
        })
    }

    /// Edit one line of text. `None` means that the person went back.
    pub fn input(
        &mut self,
        header: &[Line],
        prompt: &str,
        check: impl Fn(&str) -> Result<(), String>,
    ) -> io::Result<Option<String>> {
        let mut text: Vec<char> = Vec::new();
        let mut at = 0;
        let mut error = None;
        loop {
            let mut lines = header.to_vec();
            let label = format!(" {} {}", self.symbol("pointer"), self.printable(prompt));
            let mut entry = vec![(Style::PLAIN.bold(), label)];
            let shown: String = text[..at].iter().collect();
            entry.push((Style::PLAIN, format!(" {}", self.printable(&shown))));
            // The hardware cursor is hidden while the panel is open.
            entry.push((Style::ACCENT, "▏".into()));
            if !self.symbols {
                entry.last_mut().expect("just added").1 = "_".into();
            }
            let rest: String = text[at..].iter().collect();
            entry.push((Style::PLAIN, self.printable(&rest)));
            lines.extend(fold(entry, self.width()));
            if let Some(message) = &error {
                lines.push(Line::new());
                let message = format!("{} {message}", self.symbol("error"));
                lines.extend(self.wrap(Style::ERROR, &message, 1));
            }
            self.paint(lines)?;
            let Some(key) = self.key()? else {
                if self.signal().is_some() {
                    return Ok(None);
                }
                continue;
            };
            if is_back(&key) {
                return Ok(None);
            }
            match key.code {
                KeyCode::Enter => {
                    let answer: String = text.iter().collect();
                    match check(&answer) {
                        Ok(()) => return Ok(Some(answer)),
                        Err(message) => error = Some(message),
                    }
                    continue;
                }
                KeyCode::Char('u') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                    text.drain(..at);
                    at = 0;
                }
                KeyCode::Char(c)
                    if !key
                        .modifiers
                        .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) =>
                {
                    text.insert(at, c);
                    at += 1;
                }
                KeyCode::Backspace if at > 0 => {
                    at -= 1;
                    text.remove(at);
                }
                KeyCode::Delete if at < text.len() => {
                    text.remove(at);
                }
                KeyCode::Left => at = at.saturating_sub(1),
                KeyCode::Right => at = (at + 1).min(text.len()),
                KeyCode::Home => at = 0,
                KeyCode::End => at = text.len(),
                _ => continue,
            }
            error = None;
        }
    }

    fn draw<K>(&mut self, view: &View<K>, selected: usize) -> io::Result<()> {
        let width = self.width();
        let height = usize::from(size().map_or(24, |(_, rows)| rows)).max(4);
        let mut top = view.header.clone();
        let hint = self.printable(&view.hint);
        let mut title = vec![(
            Style::PLAIN.bold(),
            format!(" {}", self.printable(&view.title)),
        )];
        title.push((Style::IDLE, format!("   {hint}")));
        top.extend(fold(title, width));

        let label_width = view
            .rows
            .iter()
            .filter_map(|row| match row {
                Row::Item { label, value, .. } if !value.is_empty() => {
                    Some(self.printable(label).width())
                }
                _ => None,
            })
            .max()
            .unwrap_or(0)
            .clamp(22, 48);
        let mut list: Vec<Line> = Vec::new();
        let mut chosen = 0..0;
        let mut index = 0;
        for row in &view.rows {
            match row {
                Row::Divider(text) if text.is_empty() => list.push(line(
                    Style::IDLE,
                    format!("   {}", self.symbol("separator").repeat(14)),
                )),
                Row::Divider(text) => {
                    let dash = self.symbol("separator").repeat(2);
                    list.extend(self.wrap(Style::IDLE, &format!("{dash} {text} {dash}"), 1));
                }
                Row::Item {
                    label,
                    value,
                    style,
                    ..
                } => {
                    let active = index == selected;
                    let lines = self.item(label, value, *style, active, label_width);
                    if active {
                        chosen = list.len()..list.len() + lines.len();
                    }
                    list.extend(lines);
                    index += 1;
                }
            }
        }

        // The list keeps some rows even if the header does not fit.
        let room = height.saturating_sub(top.len()).max(5.min(height));
        if list.len() > room {
            top.truncate(height - room);
            let room = room.saturating_sub(2).max(1);
            let start = (chosen.end + room / 2)
                .saturating_sub(room)
                .min(chosen.start)
                .min(list.len().saturating_sub(room));
            let end = (start + room).min(list.len());
            let more = |clipped| {
                let mark = if clipped { self.symbol("more") } else { "" };
                line(Style::IDLE, format!("   {mark}"))
            };
            top.push(more(start > 0));
            top.extend_from_slice(&list[start..end]);
            top.push(more(end < list.len()));
        } else {
            top.extend(list);
        }
        self.paint(top)
    }

    fn item(
        &self,
        label: &str,
        value: &str,
        style: Style,
        active: bool,
        column: usize,
    ) -> Vec<Line> {
        let width = self.width();
        let label = self.printable(label);
        let value = self.printable(value);
        let (mark, tint) = if active {
            (self.symbol("pointer"), Style::ACCENT.bold())
        } else {
            (" ", Style::PLAIN)
        };
        let head = format!(" {mark} ");
        let room = width.saturating_sub(3).max(4);
        if value.is_empty() || column + 2 + value.width() > room || label.width() > column {
            // Put the value below. Names of programs are cut: their own screen has them whole.
            let mut lines = vec![vec![(tint, head), (tint, cut(&label, room))]];
            if !value.is_empty() {
                lines.extend(
                    wrap(&value, room.saturating_sub(2).max(4))
                        .into_iter()
                        .map(|text| line(style, format!("     {text}"))),
                );
            }
            return lines;
        }
        let gap = " ".repeat(column + 2 - label.width());
        vec![vec![(tint, head), (tint, label + &gap), (style, value)]]
    }

    fn paint(&mut self, lines: Vec<Line>) -> io::Result<()> {
        let size = size()?;
        if self
            .drawn
            .as_ref()
            .is_some_and(|(old, area)| *old == lines && *area == size)
        {
            return Ok(());
        }
        let mut out = stdout().lock();
        for (row, line) in lines.iter().take(usize::from(size.1)).enumerate() {
            queue!(out, MoveTo(0, u16::try_from(row).unwrap_or(u16::MAX)))?;
            for (style, text) in line {
                if style.bold {
                    queue!(out, SetAttribute(Attribute::Bold))?;
                }
                if let (true, Some(color)) = (self.color, style.color) {
                    queue!(out, SetForegroundColor(self.tint(color)))?;
                }
                queue!(out, Print(text), SetAttribute(Attribute::Reset))?;
            }
            queue!(out, Clear(ClearType::UntilNewLine))?;
        }
        if lines.len() < usize::from(size.1) {
            let row = u16::try_from(lines.len()).unwrap_or(u16::MAX);
            queue!(out, MoveTo(0, row), Clear(ClearType::FromCursorDown))?;
        }
        out.flush()?;
        drop(out);
        self.drawn = Some((lines, size));
        Ok(())
    }

    /// Show a message while a command runs.
    pub fn say(&mut self, lines: Vec<Line>) -> io::Result<()> {
        self.paint(lines)
    }

    fn tint(&self, (r, g, b): Rgb) -> Color {
        if self.truecolor {
            return Color::Rgb { r, g, b };
        }
        // The nearest entry of the 6x6x6 cube in the 256-color palette.
        let level = |value: u8| match value {
            0..48 => 0,
            48..115 => 1,
            _ => (value - 35) / 40,
        };
        Color::AnsiValue(16 + 36 * level(r) + 6 * level(g) + level(b))
    }
}

fn is_back(key: &KeyEvent) -> bool {
    // Someone who expects Ctrl-Z to suspend types "fg" and Enter next.
    key.code == KeyCode::Esc
        || key.modifiers.contains(KeyModifiers::CONTROL)
            && matches!(key.code, KeyCode::Char('c' | 'z'))
}

fn cut(text: &str, width: usize) -> String {
    if text.width() <= width {
        return text.to_owned();
    }
    let mut out = String::new();
    let mut used = 0;
    for c in text.chars() {
        used += c.width().unwrap_or(0);
        if used + 3 > width {
            break;
        }
        out.push(c);
    }
    out + "..."
}

/// Wrap at spaces. A word that is too long continues on the next line.
pub fn wrap(text: &str, width: usize) -> Vec<String> {
    let mut lines = vec![String::new()];
    let mut used = 0;
    for word in text.split(' ') {
        let size = word.width();
        if used > 0 && used + 1 + size > width {
            lines.push(String::new());
            used = 0;
        } else if used > 0 {
            lines.last_mut().expect("never empty").push(' ');
            used += 1;
        }
        for c in word.chars() {
            let size = c.width().unwrap_or(0);
            if used + size > width {
                lines.push(String::new());
                used = 0;
            }
            lines.last_mut().expect("never empty").push(c);
            used += size;
        }
    }
    lines
}

/// Continue a styled line below when it does not fit.
fn fold(parts: Line, width: usize) -> Vec<Line> {
    let mut lines = vec![Line::new()];
    let mut used = 0;
    for (style, text) in parts {
        let size = text.width();
        if used > 0 && used + size > width && size < width {
            lines.push(line(style, format!(" {}", text.trim_start())));
            used = 1 + text.trim_start().width();
            continue;
        }
        let mut piece = String::new();
        for c in text.chars() {
            let size = c.width().unwrap_or(0);
            if used + size > width {
                lines
                    .last_mut()
                    .expect("never empty")
                    .push((style, std::mem::take(&mut piece)));
                lines.push(Line::new());
                used = 0;
            }
            piece.push(c);
            used += size;
        }
        lines.last_mut().expect("never empty").push((style, piece));
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrapping_loses_no_text() {
        let text = "one two /a/very/long/path/that/does/not/fit three";
        for width in 4..60 {
            let lines = wrap(text, width);
            assert!(lines.iter().all(|line| line.width() <= width), "{lines:?}");
            assert_eq!(lines.concat().replace(' ', ""), text.replace(' ', ""));
        }
        assert_eq!(wrap("one two three", 8), ["one two", "three"]);
    }

    #[test]
    fn folding_keeps_every_part() {
        let parts = vec![
            (Style::PLAIN, "title".into()),
            (Style::IDLE, "   a hint".into()),
        ];
        assert_eq!(fold(parts.clone(), 40).len(), 1);
        assert_eq!(fold(parts, 10).len(), 2);
        assert_eq!(fold(line(Style::PLAIN, "x".repeat(25)), 10).len(), 3);
    }
}
