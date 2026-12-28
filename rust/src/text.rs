use std::borrow::Cow;

/// Escape terminal control characters in text meant for a person.
pub fn escape_controls(text: &str, multiline: bool) -> Cow<'_, str> {
    let escape = |c: char| c.is_control() && !(multiline && c == '\n');
    if !text.contains(escape) {
        return Cow::Borrowed(text);
    }
    let mut escaped = String::with_capacity(text.len());
    for c in text.chars() {
        if escape(c) {
            escaped.extend(c.escape_default());
        } else {
            escaped.push(c);
        }
    }
    Cow::Owned(escaped)
}
