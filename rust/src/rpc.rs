//! One request per socket. Never retry a possibly consumed operation.
use crate::{Failure, target::Target};
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::Value;
use std::{io::Write, net::Shutdown, os::unix::net::UnixStream, time::Duration};

#[derive(Deserialize)]
#[serde(untagged)]
enum Reply<T> {
    Error { error: String, code: Option<String> },
    Success(T),
}

pub fn transport(error: impl std::fmt::Display) -> Failure {
    Failure::new(
        "transport",
        format!("Daemon RPC failed ({error}). See daemon.log"),
    )
}

impl Target {
    pub fn call<T: DeserializeOwned>(&self, request: Value) -> Result<T, Failure> {
        let (socket, started) = self.connect().map_err(transport)?;
        exchange(socket, request).map_err(|mut failure| {
            // The ID may belong to a session that ended with the previous daemon.
            if started && failure.code == "not_found" {
                failure.message = format!(
                    "Daemon restarted and the session no longer exists: {}",
                    failure.message
                );
            }
            failure
        })
    }
}

/// Send one request on a connection that is already open.
pub fn exchange<T: DeserializeOwned>(socket: UnixStream, request: Value) -> Result<T, Failure> {
    exchange_within(socket, request, Duration::from_secs(10))
}

/// Like `exchange`, allowing `margin` on top of the wait that the request asks for.
pub fn exchange_within<T: DeserializeOwned>(
    mut socket: UnixStream,
    request: Value,
    margin: Duration,
) -> Result<T, Failure> {
    let wait = Duration::from_secs(request["timeout"].as_u64().unwrap_or(0));
    socket
        .set_read_timeout(Some(wait.saturating_add(margin)))
        .map_err(transport)?;
    socket.set_write_timeout(Some(margin)).map_err(transport)?;
    socket
        .write_all(request.to_string().as_bytes())
        .map_err(transport)?;
    socket.shutdown(Shutdown::Write).map_err(transport)?;
    match serde_json::from_reader(std::io::BufReader::new(socket)).map_err(transport)? {
        Reply::Error { error, code } => Err(Failure::new(
            match code.as_deref() {
                Some("not_found") => "not_found",
                Some("invalid_pattern") => "invalid_pattern",
                Some("unsupported") => "unsupported",
                _ => "daemon",
            },
            error,
        )),
        Reply::Success(value) => Ok(value),
    }
}
