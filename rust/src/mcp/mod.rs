//! One MCP connection owns all its PTYs. Never resolve a daemon target here.
mod config;
mod registration;
pub mod setup;
mod tools;

use serde_json::{Value, json};
use signal_hook::{
    consts::{SIGHUP, SIGINT, SIGTERM},
    flag,
};
use std::{
    io::{self, BufRead, Read, Write},
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, RecvTimeoutError},
    },
    thread,
    time::{Duration, Instant},
};
use tools::Tools;

const VERSIONS: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const MAX_LINE: usize = 65536;

#[derive(PartialEq)]
enum Phase {
    New,
    Initialized,
    Ready,
}

struct Server {
    phase: Phase,
    tools: Tools,
}

fn error(id: &Value, code: i32, message: &str) -> Value {
    json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}})
}

impl Server {
    fn dispatch(&mut self, message: Value) -> Option<Value> {
        let invalid = || Some(error(&Value::Null, -32600, "Invalid request"));
        if message["jsonrpc"] != "2.0" {
            return invalid();
        }
        let Some(method) = message.get("method") else {
            if message.get("result").is_some() || message.get("error").is_some() {
                return self.tools.approval(&message);
            }
            return invalid();
        };
        let Some(method) = method.as_str() else {
            return invalid();
        };
        let Some(id) = message.get("id") else {
            match method {
                "notifications/initialized" if self.phase == Phase::Initialized => {
                    self.phase = Phase::Ready
                }
                "notifications/cancelled" => {
                    return self.tools.cancel(&message["params"]["requestId"]);
                }
                _ => (),
            }
            return None;
        };
        if !(id.is_string() || id.is_i64() || id.is_u64()) {
            return invalid();
        }
        if self.tools.busy(id) {
            return invalid();
        }
        let bad_params = || Some(error(id, -32602, "Invalid parameters"));
        let mut params = message.get("params").cloned().unwrap_or_else(|| json!({}));
        let Some(fields) = params.as_object_mut() else {
            return bad_params();
        };
        fields.remove("_meta");
        let data = match method {
            "ping" => json!({}),
            "initialize" if self.phase == Phase::New => {
                let Some(requested) = params["protocolVersion"].as_str() else {
                    return bad_params();
                };
                let version = if VERSIONS.contains(&requested) {
                    requested
                } else {
                    VERSIONS[0]
                };
                let elicitation = &params["capabilities"]["elicitation"];
                self.tools.forms = version >= "2025-06-18"
                    && (elicitation["form"].is_object() || elicitation == &json!({}));
                self.phase = Phase::Initialized;
                json!({"protocolVersion":version,"capabilities":{"tools":{}},
                    "serverInfo":{"name":"latch-rs","version":env!("CARGO_PKG_VERSION")}})
            }
            "initialize" => return invalid(),
            _ if self.phase != Phase::Ready => {
                return Some(error(id, -32002, "Server not initialized"));
            }
            "tools/list" => tools::list(),
            "tools/call" => {
                fields.entry("arguments").or_insert_with(|| json!({}));
                if !params["arguments"].is_object() {
                    return bad_params();
                }
                let Some(name) = params["name"].as_str().map(str::to_owned) else {
                    return bad_params();
                };
                let Ok(call) = serde_json::from_value(params) else {
                    if tools::known(&name) {
                        return Some(tools::error(id, "invalid_arguments"));
                    }
                    return bad_params();
                };
                return self
                    .tools
                    .call(id, call)
                    .unwrap_or_else(|code| Some(tools::error(id, code)));
            }
            _ => return Some(error(id, -32601, "Method not found")),
        };
        Some(json!({"jsonrpc":"2.0","id":id,"result":data}))
    }
}

// Discard oversized frames without allocating for the rest of the line.
fn read_frame(input: &mut impl BufRead) -> io::Result<Option<Result<Value, ()>>> {
    let mut line = Vec::new();
    let n = input
        .by_ref()
        .take((MAX_LINE + 1) as u64)
        .read_until(b'\n', &mut line)?;
    if n == 0 {
        return Ok(None);
    }
    if !line.ends_with(b"\n") {
        if n > MAX_LINE {
            input.skip_until(b'\n')?;
        }
        return Ok(Some(Err(())));
    }
    Ok(Some(serde_json::from_slice(&line).map_err(|_| ())))
}

// A burst can fill the queue briefly even with a responsive host. Apply
// bounded backpressure without blocking signal-driven shutdown indefinitely.
fn enqueue(
    output: &mpsc::SyncSender<Value>,
    mut reply: Value,
    stop: &AtomicBool,
) -> Result<(), String> {
    let deadline = Instant::now() + Duration::from_secs(1);
    while !stop.load(Ordering::Relaxed) {
        match output.try_send(reply) {
            Ok(()) => return Ok(()),
            Err(mpsc::TrySendError::Full(value)) if Instant::now() < deadline => {
                reply = value;
                thread::sleep(Duration::from_millis(1));
            }
            Err(_) => return Err("Output stream closed or stalled".into()),
        }
    }
    Ok(())
}

pub fn serve(path: &Path) -> Result<(), String> {
    // Pin the helper executable across package upgrades, just like the daemon.
    let executable = std::env::current_exe()
        .and_then(std::fs::File::open)
        .map_err(|e| e.to_string())?;
    executable
        .try_lock_shared()
        .map_err(|_| "Release is being removed")?;
    let programs = config::load(path)?;
    let stop = Arc::new(AtomicBool::new(false));
    for sig in [SIGINT, SIGTERM, SIGHUP] {
        flag::register(sig, stop.clone()).map_err(|e| e.to_string())?;
    }
    let mut server = Server {
        phase: Phase::New,
        tools: Tools::new(programs)?,
    };
    let (tx, rx) = mpsc::sync_channel(16);
    thread::spawn(move || {
        let mut input = io::stdin().lock();
        while let Ok(Some(frame)) = read_frame(&mut input) {
            if tx.send(frame).is_err() {
                break;
            }
        }
    });

    // Neither an idle stdin nor a host that stops draining stdout may pin PTYs.
    let (output, replies) = mpsc::sync_channel::<Value>(32);
    let (finished, done) = mpsc::channel();
    let closed = stop.clone();
    thread::spawn(move || {
        let mut writer = io::stdout().lock();
        for reply in replies {
            if writeln!(writer, "{reply}")
                .and_then(|_| writer.flush())
                .is_err()
            {
                closed.store(true, Ordering::Relaxed);
                break;
            }
        }
        let _ = finished.send(());
    });
    while !stop.load(Ordering::Relaxed) {
        let response = match rx.recv_timeout(server.tools.poll_interval()) {
            Ok(Ok(message)) => server.dispatch(message),
            Ok(Err(())) => Some(error(
                &Value::Null,
                -32700,
                "Invalid or oversized JSON line",
            )),
            Err(RecvTimeoutError::Timeout) => None,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        for reply in response.into_iter().chain(server.tools.poll()) {
            enqueue(&output, reply, &stop)?;
        }
    }
    drop(server);
    drop(output);
    let _ = done.recv_timeout(Duration::from_millis(200));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_line_limit_and_recovery() {
        let mut bytes = vec![b' '; MAX_LINE - 2];
        bytes.extend_from_slice(b"{}\n");
        bytes.extend(vec![b'x'; MAX_LINE + 1]);
        bytes.extend_from_slice(b"\n42\n");
        let mut input = bytes.as_slice();
        assert_eq!(read_frame(&mut input).unwrap(), Some(Ok(json!({}))));
        assert_eq!(read_frame(&mut input).unwrap(), Some(Err(())));
        assert_eq!(read_frame(&mut input).unwrap(), Some(Ok(json!(42))));
        assert_eq!(read_frame(&mut input).unwrap(), None);
    }

    #[test]
    fn only_negotiated_form_capability_allows_prompts() {
        for (requested, capability, forms) in [
            ("2025-03-26", json!({}), false),
            ("2025-06-18", json!({}), true),
            ("2025-11-25", json!({"url":{}}), false),
            ("2025-11-25", json!({"form":{}}), true),
        ] {
            let mut server = Server {
                phase: Phase::New,
                tools: Tools::new(Default::default()).unwrap(),
            };
            let reply = server
                .dispatch(json!({"jsonrpc":"2.0","id":1,"method":"initialize",
                    "params":{"protocolVersion":requested,"capabilities":{"elicitation":capability}}
                }))
                .unwrap();
            assert_eq!(reply["result"]["protocolVersion"], requested);
            assert_eq!(server.tools.forms, forms);
        }
    }
}
