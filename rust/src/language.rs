//! Texts of the panel and the language that the person chose for it.
use crate::{Failure, mcp::setup::publish, skill};
use serde_json::{Value, json};
use std::{collections::BTreeMap, env, fs, path::PathBuf};

const CATALOGS: [(&str, &str); 2] = [
    ("en", include_str!("../locales/en.json")),
    ("es", include_str!("../locales/es.json")),
];

pub struct Texts {
    pub code: &'static str,
    texts: BTreeMap<String, String>,
}

impl Texts {
    pub fn load(code: &'static str) -> Self {
        let source = CATALOGS
            .iter()
            .find(|(name, _)| *name == code)
            .map_or(CATALOGS[0].1, |(_, source)| source);
        Self {
            code,
            texts: serde_json::from_str(source).expect("the catalogs are tested"),
        }
    }

    pub fn get(&self, key: &str) -> String {
        self.texts.get(key).cloned().unwrap_or_else(|| key.into())
    }

    /// Fill in the `{name}` fields of a text.
    pub fn fill(&self, key: &str, fields: &[(&str, &str)]) -> String {
        fields.iter().fold(self.get(key), |text, (name, value)| {
            text.replace(&format!("{{{name}}}"), value)
        })
    }

    /// Choose between `key.one` and `key.many`.
    pub fn count(&self, key: &str, count: usize) -> String {
        let form = if count == 1 { "one" } else { "many" };
        self.fill(&format!("{key}.{form}"), &[("count", &count.to_string())])
    }
}

/// Code and own name of every language.
pub fn available() -> Vec<(&'static str, String)> {
    CATALOGS
        .iter()
        .map(|(code, _)| (*code, Texts::load(code).get("language.name")))
        .collect()
}

fn known(code: &str) -> Option<&'static str> {
    let code = code.trim();
    CATALOGS
        .iter()
        .map(|(name, _)| *name)
        .find(|name| *name == code)
}

fn preference() -> Result<PathBuf, Failure> {
    let base = match env::var_os("XDG_CONFIG_HOME").map(PathBuf::from) {
        Some(path) if path.is_absolute() => path,
        _ => skill::home()?.join(".config"),
    };
    Ok(base.join("latch/language"))
}

pub fn current() -> &'static str {
    env::var("LATCH_LANG")
        .ok()
        .and_then(|code| known(&code))
        .or_else(|| known(&fs::read_to_string(preference().ok()?).ok()?))
        .unwrap_or(CATALOGS[0].0)
}

pub fn run(code: Option<&str>) -> Result<(Value, String), Failure> {
    let codes = CATALOGS.map(|(name, _)| name);
    let chosen = match code {
        None => current(),
        Some(code) => {
            let chosen = known(code).ok_or_else(|| {
                Failure::new(
                    "usage",
                    format!(
                        "Unknown language '{code}'. Choose one of: {}",
                        codes.join(", ")
                    ),
                )
            })?;
            let path = preference()?;
            path.parent()
                .map_or(Ok(()), fs::create_dir_all)
                .and_then(|()| publish(&path, &format!("{chosen}\n"), 0o644, true))
                .map_err(|error| Failure::new("context", format!("{}: {error}", path.display())))?;
            chosen
        }
    };
    Ok((
        json!({"language": chosen, "available": codes}),
        chosen.to_owned(),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    fn fields(text: &str) -> BTreeSet<&str> {
        text.split('{')
            .skip(1)
            .filter_map(|rest| rest.split_once('}').map(|(name, _)| name))
            .collect()
    }

    #[test]
    fn catalogs_have_the_same_texts_and_fields() {
        let english = Texts::load("en").texts;
        for (code, _) in CATALOGS {
            let other = Texts::load(code).texts;
            assert!(english.keys().eq(other.keys()), "{code}");
            for (key, text) in &english {
                assert_eq!(fields(text), fields(&other[key]), "{code} {key}");
            }
        }
    }

    #[test]
    fn every_text_that_the_panel_uses_exists() {
        let texts = Texts::load("en").texts;
        let pattern = regex::Regex::new(r#"\.(get|fill|count)\(\s*"([a-z.-]+)""#).unwrap();
        let mut used = 0;
        for source in [
            include_str!("panel/mod.rs"),
            include_str!("panel/screens.rs"),
            include_str!("panel/terminal.rs"),
        ] {
            for found in pattern.captures_iter(source) {
                used += 1;
                let key = &found[2];
                if &found[1] == "count" {
                    for form in ["one", "many"] {
                        assert!(texts.contains_key(&format!("{key}.{form}")), "{key}");
                    }
                } else {
                    assert!(texts.contains_key(key), "{key}");
                }
            }
        }
        assert!(used > 30, "{used}");
    }
}
