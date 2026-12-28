//! Preserve the user's document byte-for-byte outside one inserted fragment.
use clap::ValueEnum;
use serde::{
    Deserialize, Serialize,
    de::{self, MapAccess, Visitor},
};
use serde_json::{Value, json, value::RawValue};
use std::{collections::BTreeMap, fmt, path::Path};

const NAME: &str = "latch_native";
const CONFLICT: &str = "A latch_native registration already exists";
const INVALID: &str = "Invalid or unsupported host configuration";

#[derive(Clone, Copy, PartialEq, Eq, ValueEnum, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Host {
    Claude,
    Codex,
    Kimi,
    Kilo,
    Opencode,
    Cline,
    Goose,
    Pi,
    Lumo,
    Agy,
}

type Edit = Result<(usize, String), &'static str>;

impl Host {
    pub fn entry(self, binary: &Path, policy: &Path) -> Value {
        let args = json!(["mcp", "--config", policy]);
        let mut entry = json!({"command":binary,"args":args});
        match self {
            Self::Claude => entry["type"] = json!("stdio"),
            Self::Kimi => {
                entry["transport"] = json!("stdio");
                entry["deferred"] = json!(false);
            }
            Self::Kilo | Self::Opencode => {
                entry = json!({"type":"local","command":[binary,"mcp","--config",policy]});
                if self == Self::Kilo {
                    entry["enabled"] = json!(true);
                }
            }
            Self::Cline => {
                entry = json!({"transport":{"type":"stdio","command":binary,"args":args}})
            }
            Self::Goose => {
                entry = json!({"type":"stdio","name":NAME,"enabled":true,"cmd":binary,"args":args,"envs":{}})
            }
            Self::Pi => entry["exposure"] = json!("direct"),
            Self::Codex | Self::Lumo | Self::Agy => (),
        }
        entry
    }

    pub fn insertion(self, source: &str, entry: &Value) -> Edit {
        let keys: &[&str] = match self {
            Self::Codex => return codex(source, entry),
            Self::Goose => return goose(source, entry),
            Self::Kilo => &["mcp"],
            Self::Opencode => &["mcp", "servers"],
            _ => &["mcpServers"],
        };
        let mut child = json!({(NAME): entry});
        if source.trim().is_empty() {
            for key in keys.iter().rev() {
                child = json!({(*key): child});
            }
            if self == Self::Kilo {
                // Kilo reformats project files on first read to insert this key.
                child["$schema"] = json!("https://app.kilo.ai/config.json");
            }
            return Ok((source.len(), format!("{child}\n")));
        }
        let mut target = source;
        for (index, key) in keys.iter().enumerate() {
            let fields = object(target)?;
            if let Some(raw) = fields.get(*key) {
                target = raw.get();
            } else {
                for key in keys[index + 1..].iter().rev() {
                    child = json!({(*key): child});
                }
                return add_member(source, target, key, &child);
            }
        }
        add_member(source, target, NAME, entry)
    }
}

// Borrow the original JSON spans, including string escapes. Reject duplicate
// keys on the path to the registration instead of selecting one silently.
fn object(source: &str) -> Result<BTreeMap<String, &RawValue>, &'static str> {
    struct Fields;
    impl<'de> Visitor<'de> for Fields {
        type Value = BTreeMap<String, &'de RawValue>;
        fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
            f.write_str("an object")
        }
        fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
            let mut fields = BTreeMap::new();
            while let Some((key, value)) = map.next_entry()? {
                if fields.insert(key, value).is_some() {
                    return Err(de::Error::custom("duplicate key"));
                }
            }
            Ok(fields)
        }
    }
    let mut de = serde_json::Deserializer::from_str(source);
    let fields = serde::Deserializer::deserialize_map(&mut de, Fields).map_err(|_| INVALID)?;
    de.end().map_err(|_| INVALID)?;
    Ok(fields)
}

fn add_member(source: &str, target: &str, key: &str, entry: &Value) -> Edit {
    let fields = object(target)?;
    if fields.contains_key(key) {
        return Err(CONFLICT);
    }
    let offset =
        target.as_ptr() as usize - source.as_ptr() as usize + target.find('{').ok_or(INVALID)? + 1;
    let comma = if fields.is_empty() { "" } else { "," };
    Ok((offset, format!("\"{key}\":{entry}{comma}")))
}

fn codex(source: &str, entry: &Value) -> Edit {
    use toml_edit::DocumentMut;
    let before = source.parse::<DocumentMut>().map_err(|_| INVALID)?;
    if let Some(servers) = before.get("mcp_servers") {
        let table = servers.as_table_like().ok_or(INVALID)?;
        if table.contains_key(NAME) {
            return Err(CONFLICT);
        }
    }
    let fragment = format!(
        "\n[mcp_servers.{NAME}]\ncommand = {}\nargs = {}\n",
        entry["command"], entry["args"]
    );
    let combined = format!("{source}{fragment}")
        .parse::<DocumentMut>()
        .map_err(|_| INVALID)?;
    let command = combined
        .get("mcp_servers")
        .and_then(|item| item.get(NAME))
        .and_then(|item| item.get("command"))
        .and_then(|item| item.as_str());
    if command != entry["command"].as_str() {
        return Err(INVALID);
    }
    Ok((source.len(), fragment))
}

fn goose(source: &str, entry: &Value) -> Edit {
    use serde_yaml_ng as yaml;
    let original: yaml::Value = yaml::from_str(source).map_err(|_| INVALID)?;
    let mut expected = if original.is_null() {
        yaml::Value::Mapping(Default::default())
    } else {
        original
    };
    let root = expected.as_mapping_mut().ok_or(INVALID)?;
    let (offset, fragment) = if let Some(extensions) = root.get_mut("extensions") {
        let map = extensions.as_mapping().ok_or(INVALID)?;
        if map.contains_key(NAME) {
            return Err(CONFLICT);
        }
        // Only edit a plain top-level block or a JSON-compatible inline map.
        let start = source
            .match_indices("extensions:")
            .find(|(i, _)| *i == 0 || source.as_bytes()[i - 1] == b'\n')
            .map(|(i, k)| i + k.len())
            .ok_or(INVALID)?;
        let tail = &source[start..];
        let line = tail.lines().next().unwrap_or_default();
        if line.trim_start().starts_with('{') {
            let pos = start + line.find('{').ok_or(INVALID)? + 1;
            let sep = if map.is_empty() { "" } else { "," };
            (pos, format!("\"{NAME}\":{entry}{sep}"))
        } else {
            let indent = tail
                .lines()
                .skip(1)
                .find(|s| !s.trim().is_empty() && !s.trim_start().starts_with('#'))
                .map(|s| s.len() - s.trim_start().len())
                .ok_or(INVALID)?;
            (
                start + line.len(),
                format!("\n{}{NAME}: {entry}", " ".repeat(indent)),
            )
        }
    } else {
        (source.len(), format!("\nextensions:\n  {NAME}: {entry}\n"))
    };
    expected["extensions"][NAME] = yaml::to_value(entry).map_err(|_| INVALID)?;
    let mut updated = source.to_owned();
    updated.insert_str(offset, &fragment);
    if yaml::from_str::<yaml::Value>(&updated).map_err(|_| INVALID)? != expected {
        return Err(INVALID);
    }
    Ok((offset, fragment))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_inserts_into_the_selected_object_only() {
        let original = r#" {"nested":{"mcpServers":{}},"mcp\u0053ervers":{},"other":1.0}"#;
        let (pos, text) = Host::Pi.insertion(original, &json!({})).unwrap();
        let mut edited = original.to_owned();
        edited.insert_str(pos, &text);
        assert_eq!(
            edited,
            r#" {"nested":{"mcpServers":{}},"mcp\u0053ervers":{"latch_native":{}},"other":1.0}"#
        );
    }

    #[test]
    fn codex_rejects_non_table_servers() {
        let entry = Host::Codex.entry(Path::new("/bin/latch-rs"), Path::new("/policy"));
        for source in ["[[mcp_servers]]", "mcp_servers = false", "mcp_servers = []"] {
            assert_eq!(Host::Codex.insertion(source, &entry), Err(INVALID));
        }
    }

    #[test]
    fn goose_accepts_empty_inline_extension_map() {
        let entry = Host::Goose.entry(Path::new("/bin/latch-rs"), Path::new("/policy"));
        let source = "extensions: {} # retain\n";
        let (pos, text) = Host::Goose.insertion(source, &entry).unwrap();
        let mut edited = source.to_owned();
        edited.insert_str(pos, &text);
        assert!(edited.ends_with("} # retain\n"));
        assert_eq!(Host::Goose.insertion(&edited, &entry), Err(CONFLICT));
    }
}
