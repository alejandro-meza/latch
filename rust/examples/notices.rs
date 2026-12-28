//! Print third-party Rust dependency license notices for a target platform.
//!
//! A packaging tool, kept as an example so that no release contains it.

use serde_json::Value;
use std::{
    collections::{BTreeSet, HashSet},
    env, fs,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
};

const LICENSE_NAMES: [&str; 5] = ["license", "licence", "copying", "notice", "copyright"];

fn main() -> ExitCode {
    let mut args = env::args().skip(1);
    let (Some(target), None) = (args.next(), args.next()) else {
        eprintln!("Usage: notices TARGET (for example x86_64-unknown-linux-gnu)");
        return ExitCode::from(2);
    };
    match metadata(&target).and_then(|metadata| render(&target, &metadata)) {
        Ok(text) => {
            print!("{text}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("notices: {error}");
            ExitCode::FAILURE
        }
    }
}

fn metadata(target: &str) -> Result<Value, String> {
    let output = Command::new(env::var_os("CARGO").unwrap_or_else(|| "cargo".into()))
        .args(["metadata", "--locked", "--offline", "--format-version", "1"])
        .args(["--filter-platform", target, "--manifest-path"])
        .arg(concat!(env!("CARGO_MANIFEST_DIR"), "/Cargo.toml"))
        .output()
        .map_err(|error| format!("cannot run cargo metadata: {error}"))?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        return Err(format!("cargo metadata failed: {}", detail.trim()));
    }
    serde_json::from_slice(&output.stdout)
        .map_err(|error| format!("cargo metadata returned invalid JSON: {error}"))
}

fn text<'a>(value: &'a Value, key: &str) -> Result<&'a str, String> {
    value[key]
        .as_str()
        .ok_or_else(|| format!("cargo metadata has no {key}"))
}

fn list<'a>(value: &'a Value, key: &str) -> Result<&'a Vec<Value>, String> {
    value[key]
        .as_array()
        .ok_or_else(|| format!("cargo metadata has no {key}"))
}

fn render(target: &str, metadata: &Value) -> Result<String, String> {
    let resolve = &metadata["resolve"];
    let root = text(resolve, "root")?;
    let included = list(resolve, "nodes")?
        .iter()
        .map(|node| text(node, "id"))
        .collect::<Result<HashSet<_>, _>>()?;
    let mut dependencies = Vec::new();
    for package in list(metadata, "packages")? {
        let id = text(package, "id")?;
        if included.contains(id) && id != root && !package["source"].is_null() {
            dependencies.push((text(package, "name")?, text(package, "version")?, package));
        }
    }
    dependencies.sort_by_key(|(name, version, _)| (name.to_lowercase(), *version));

    let mut out = format!(
        "Third-party Rust dependency notices\nTarget: {target}\n\n\
         The following packages are in the resolved build dependency graph.\n"
    );
    for (name, version, package) in dependencies {
        let license = package["license"].as_str().unwrap_or("Not specified");
        out += &format!("\n{name} {version}\nSPDX-License-Identifier: {license}\n");
        let failed = |error| format!("cannot read license material for {name} {version}: {error}");
        let files = license_files(package).map_err(failed)?;
        if files.is_empty() {
            return Err(format!("missing license material for {name} {version}"));
        }
        let mut notices = Vec::new();
        for path in files {
            let bytes =
                fs::read(&path).map_err(|error| failed(format!("{}: {error}", path.display())))?;
            let body = String::from_utf8_lossy(&bytes).replace("\r\n", "\n");
            let body = match body.trim() {
                "" => "(empty file)",
                body => body,
            };
            notices.push(format!("--- {} ---\n{body}\n", file_name(&path)));
        }
        out += &notices.join("\n");
    }
    Ok(out)
}

/// The recognized top-level license and notice files of a package.
fn license_files(package: &Value) -> Result<Vec<PathBuf>, String> {
    let root = Path::new(text(package, "manifest_path")?)
        .parent()
        .ok_or("the manifest has no directory")?;
    let mut found = BTreeSet::new();
    let mut add = |path: PathBuf| {
        path.canonicalize()
            .map(|path| found.insert(path))
            .map_err(|error| format!("{}: {error}", path.display()))
    };
    // Cargo accepts a declared license file with any name or location.
    if let Some(declared) = package["license_file"].as_str() {
        add(root.join(declared))?;
    }
    for entry in fs::read_dir(root).map_err(|error| error.to_string())? {
        let path = entry.map_err(|error| error.to_string())?.path();
        if path.is_file() && is_license(&path) {
            add(path)?;
        }
    }
    let mut files: Vec<_> = found.into_iter().collect();
    files.sort_by_key(|path| file_name(path).to_lowercase());
    Ok(files)
}

fn is_license(path: &Path) -> bool {
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    let stem = stem.to_lowercase().replace(['_', ' '], "-");
    LICENSE_NAMES.iter().any(|name| {
        stem.strip_prefix(name)
            .is_some_and(|rest| rest.is_empty() || rest.starts_with('-'))
    })
}

fn file_name(path: &Path) -> String {
    let name = path.file_name().unwrap_or_default();
    name.to_string_lossy().into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    struct Packages(PathBuf);

    impl Packages {
        fn new(test: &str) -> Self {
            let root = env::temp_dir().join(format!("latch-notices-{}-{test}", std::process::id()));
            fs::create_dir(&root).unwrap();
            Self(root)
        }

        fn add(&self, name: &str, files: &[(&str, &[u8])]) -> Value {
            let root = self.0.join(name);
            fs::create_dir(&root).unwrap();
            for (file, body) in files {
                fs::write(root.join(file), body).unwrap();
            }
            json!({"id": name, "name": name, "version": "1.0.0", "license": "MIT",
                   "source": "registry", "manifest_path": root.join("Cargo.toml")})
        }
    }

    impl Drop for Packages {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn graph(packages: &[Value]) -> Value {
        let nodes: Vec<_> = packages.iter().map(|p| json!({"id": p["id"]})).collect();
        json!({"packages": packages, "resolve": {"root": "app", "nodes": nodes}})
    }

    #[test]
    fn renders_sorted_packages_and_files() {
        let packages = Packages::new("sorted");
        let mut app = packages.add("app", &[]);
        app["source"] = Value::Null;
        let zeta = packages.add("zeta", &[("NOTICE", b" \n")]);
        let alpha = packages.add(
            "Alpha",
            &[
                ("license_mit.txt", b"\r\nfirst\r\nsecond\r\n"),
                ("LICENSE-APACHE", b"apache \xff"),
                ("licenses.rs", b"unrelated"),
                ("README.md", b"unrelated"),
            ],
        );
        let mut metadata = graph(&[app, zeta, alpha]);
        // Another platform's dependency is listed, but is not in the graph.
        let other = packages.add("other", &[]);
        metadata["packages"].as_array_mut().unwrap().push(other);
        assert_eq!(
            render("T", &metadata).unwrap(),
            "Third-party Rust dependency notices\nTarget: T\n\n\
             The following packages are in the resolved build dependency graph.\n\n\
             Alpha 1.0.0\nSPDX-License-Identifier: MIT\n\
             --- LICENSE-APACHE ---\napache \u{fffd}\n\n\
             --- license_mit.txt ---\nfirst\nsecond\n\n\
             zeta 1.0.0\nSPDX-License-Identifier: MIT\n\
             --- NOTICE ---\n(empty file)\n"
        );
    }

    #[test]
    fn includes_a_declared_license_file_once() {
        let packages = Packages::new("declared");
        let mut custom = packages.add("custom", &[("TERMS", b"terms"), ("LICENSE", b"mit")]);
        custom["license"] = Value::Null;
        for declared in ["TERMS", "LICENSE"] {
            custom["license_file"] = json!(declared);
            let text = render("T", &graph(std::slice::from_ref(&custom))).unwrap();
            assert!(text.contains("SPDX-License-Identifier: Not specified\n"));
            assert_eq!(text.matches("--- LICENSE ---").count(), 1);
            assert_eq!(text.contains("--- TERMS ---"), declared == "TERMS");
        }
    }

    #[test]
    fn a_package_without_license_text_fails() {
        let packages = Packages::new("missing");
        let bare = packages.add("bare", &[("README.md", b"MIT")]);
        assert_eq!(
            render("T", &graph(&[bare])).unwrap_err(),
            "missing license material for bare 1.0.0"
        );
    }
}
