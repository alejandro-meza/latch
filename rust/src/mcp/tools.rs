//! Calls are typed independently of the discovery schemas. Never forward raw
//! client parameters to the PTY helper or to the daemon.
use super::config::{self, Home, Program};
use crate::pty::Pty;
use regex::Regex;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    time::{Duration, Instant},
};

const CAPTURE: usize = 65536;
const SESSIONS: usize = 8;
const PENDING: usize = 16;
const APPROVAL_TIMEOUT: Duration = Duration::from_secs(60);

pub fn list() -> Value {
    let sid = json!({"type":"string","pattern":"^[0-9a-f]{32}$"});
    let tool = |name: &str, description: &str, properties: Value, required: &[&str]| {
        json!({
            "name": format!("latch_{name}"), "description":description,
            "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":false}
        })
    };
    json!({"tools":[
        tool("doctor","List configured program aliases and approval support.",json!({}),&[]),
        tool("sessions","List this connection's sessions, including exited programs.",json!({}),&[]),
        tool("run","Launch an approved program by alias. Read startup output separately.",json!({"program":{"type":"string"}}),&["program"]),
        tool("send","Send one approved literal line plus Enter. Read the response separately.",json!({"session_id":sid,"text":{"type":"string","maxLength":1024}}),&["session_id","text"]),
        tool("expect","Consume output until a Rust regex matches or a limit is reached. Default 5000 ms.",json!({"session_id":sid,"pattern":{"type":"string","minLength":1,"maxLength":512},"timeout_ms":{"type":"integer","minimum":1,"maximum":30000}}),&["session_id","pattern"]),
        tool("output","Drain currently available output once, up to 64 KiB.",json!({"session_id":sid}),&["session_id"]),
        tool("kill","Close and forget a session owned by this connection.",json!({"session_id":sid}),&["session_id"])
    ]})
}

pub fn known(name: &str) -> bool {
    list()["tools"]
        .as_array()
        .is_some_and(|all| all.iter().any(|tool| tool["name"] == name))
}

fn default_timeout() -> u64 {
    5000
}

#[derive(Deserialize)]
#[serde(tag = "name", content = "arguments", deny_unknown_fields)]
pub enum Call {
    #[serde(rename = "latch_doctor")]
    Doctor {},
    #[serde(rename = "latch_sessions")]
    Sessions {},
    #[serde(rename = "latch_run")]
    Run { program: String },
    #[serde(rename = "latch_send")]
    Send { session_id: String, text: String },
    #[serde(rename = "latch_expect")]
    Expect {
        session_id: String,
        pattern: String,
        #[serde(default = "default_timeout")]
        timeout_ms: u64,
    },
    #[serde(rename = "latch_output")]
    Output { session_id: String },
    #[serde(rename = "latch_kill")]
    Kill { session_id: String },
}

struct Session {
    alias: String,
    pty: Pty,
    // Keep bytes here until a response commits the read. Cancellation is lossless.
    output: String,
}

impl Session {
    fn capture(&mut self, sid: &str, wait: Option<(&Regex, Instant)>) -> Option<Value> {
        let mut eof = false;
        // A late wakeup must leave new bytes for the next reader.
        while self.output.len() < CAPTURE
            && wait.is_none_or(|(_, deadline)| Instant::now() < deadline)
        {
            match self.pty.read(Duration::ZERO) {
                Ok((text, ended)) => {
                    eof = ended;
                    self.output.push_str(&text);
                    if text.is_empty() || ended {
                        break;
                    }
                }
                Err(_) => return Some(json!({"code":"read_failed","session_id":sid})),
            }
        }
        let end = self
            .output
            .floor_char_boundary(CAPTURE.min(self.output.len()));
        let code = match wait {
            Some((re, _)) if re.is_match(&self.output[..end]) => None,
            _ if self.output.len() >= CAPTURE => Some("capture_limit"),
            _ if eof => Some("eof"),
            Some((_, deadline)) if Instant::now() >= deadline => Some("timeout"),
            Some(_) => return None,
            None => None,
        };
        let output: String = self.output.drain(..end).collect();
        let mut data = json!({"session_id":sid,"output":output,"eof":eof});
        if let Some(code) = code {
            data["code"] = json!(code);
        }
        Some(data)
    }
}

enum Action {
    Run(String),
    Send(String, String),
}

enum Pending {
    Read { sid: String, pattern: Regex },
    Approval { token: String, action: Action },
}

struct Request {
    id: Value,
    deadline: Instant,
    pending: Pending,
}

impl Request {
    fn owns(&self, session_id: &str) -> bool {
        match &self.pending {
            Pending::Read { sid, .. }
            | Pending::Approval {
                action: Action::Send(sid, _),
                ..
            } => sid == session_id,
            _ => false,
        }
    }
}

pub struct Tools {
    programs: BTreeMap<String, Program>,
    sessions: BTreeMap<String, Session>,
    home: Home,
    pending: Vec<Request>,
    pub forms: bool,
}

type Answer = Result<Option<Value>, &'static str>;

fn result(id: &Value, data: Value) -> Value {
    json!({"jsonrpc":"2.0","id":id,"result":{
        "isError":data.get("code").is_some(),
        "content":[{"type":"text","text":data.to_string()}],
        "structuredContent":data
    }})
}

pub fn error(id: &Value, code: &str) -> Value {
    result(id, json!({"code":code}))
}

impl Tools {
    pub fn new(programs: BTreeMap<String, Program>) -> Result<Self, String> {
        Ok(Self {
            programs,
            sessions: BTreeMap::new(),
            home: Home::create()?,
            pending: Vec::new(),
            forms: false,
        })
    }

    pub fn busy(&self, id: &Value) -> bool {
        self.pending.iter().any(|r| r.id == *id)
    }

    fn session(&mut self, sid: &str) -> Result<&mut Session, &'static str> {
        if self.pending.iter().any(|r| r.owns(sid)) {
            return Err("session_busy");
        }
        self.sessions.get_mut(sid).ok_or("unknown_session")
    }

    pub fn call(&mut self, id: &Value, call: Call) -> Answer {
        use Call::*;
        let data = match call {
            Doctor {} => {
                json!({"programs":self.programs.keys().collect::<Vec<_>>(),"elicitation":self.forms,"max_sessions":SESSIONS})
            }
            Sessions {} => json!({"sessions":self.sessions.iter_mut().map(|(sid,s)| {
                json!({"session_id":sid,"program":s.alias,"alive":s.pty.alive()})
            }).collect::<Vec<_>>()}),
            Run { program } => {
                if self.sessions.len() >= SESSIONS {
                    return Err("session_limit");
                }
                return self.authorize(id, Action::Run(program));
            }
            Send { session_id, text } => {
                self.session(&session_id)?;
                return self.authorize(id, Action::Send(session_id, text));
            }
            Expect {
                session_id,
                pattern,
                timeout_ms,
            } => {
                self.session(&session_id)?;
                if !(1..=30000).contains(&timeout_ms) {
                    return Err("invalid_timeout");
                }
                if self.pending.len() >= PENDING {
                    return Err("busy");
                }
                let pattern = config::pattern(&pattern)?;
                self.pending.push(Request {
                    id: id.clone(),
                    deadline: Instant::now() + Duration::from_millis(timeout_ms),
                    pending: Pending::Read {
                        sid: session_id,
                        pattern,
                    },
                });
                return Ok(None);
            }
            Output { session_id } => {
                return Ok(self
                    .session(&session_id)?
                    .capture(&session_id, None)
                    .map(|data| result(id, data)));
            }
            Kill { session_id } => {
                self.session(&session_id)?;
                self.sessions.remove(&session_id);
                json!({"session_id":session_id})
            }
        };
        Ok(Some(result(id, data)))
    }

    fn authorize(&mut self, id: &Value, action: Action) -> Answer {
        let (program, message) = match &action {
            Action::Run(alias) => (
                self.programs.get(alias).ok_or("unknown_program")?,
                format!("Launch configured program {alias}?"),
            ),
            Action::Send(sid, text) => {
                let alias = &self.sessions[sid].alias;
                let program = &self.programs[alias];
                if !program.allows(text) {
                    return Err("input_denied");
                }
                (
                    program,
                    format!("Send this literal line and Enter to {alias} ({sid})? {text:?}"),
                )
            }
        };
        if !program.interactive() {
            return self.perform(id, action);
        }
        if !self.forms {
            return Err("approval_required");
        }
        if self.pending.len() >= PENDING {
            return Err("busy");
        }
        let token = config::random_id()?;
        let prompt = json!({"jsonrpc":"2.0","id":token,"method":"elicitation/create",
            "params":{"message":message,"requestedSchema":{"type":"object",
                "properties":{"approve":{"type":"boolean","title":"Approve this action"}},
                "required":["approve"]}}});
        self.pending.push(Request {
            id: id.clone(),
            deadline: Instant::now() + APPROVAL_TIMEOUT,
            pending: Pending::Approval { token, action },
        });
        Ok(Some(prompt))
    }

    fn perform(&mut self, id: &Value, action: Action) -> Answer {
        let sid = match action {
            Action::Run(alias) => {
                if self.sessions.len() >= SESSIONS {
                    return Err("session_limit");
                }
                let sid = config::random_id()?;
                let pty = self.programs[&alias].launch(&mut self.home)?;
                self.sessions.insert(
                    sid.clone(),
                    Session {
                        alias,
                        pty,
                        output: String::new(),
                    },
                );
                sid
            }
            Action::Send(sid, mut text) => {
                let session = self.session(&sid)?;
                if !session.pty.alive() {
                    return Err("eof");
                }
                text.push('\n');
                if session.pty.send(&text).is_err() {
                    // A short write may have left an unterminated prefix. Never
                    // concatenate it with a separately approved line.
                    self.sessions.remove(&sid);
                    return Err("send_failed");
                }
                sid
            }
        };
        Ok(Some(result(id, json!({"session_id":sid}))))
    }

    pub fn approval(&mut self, response: &Value) -> Option<Value> {
        let pos = self.pending.iter().position(|r| {
            matches!(&r.pending,
            Pending::Approval { token, .. } if response["id"] == *token)
        })?;
        let req = self.pending.swap_remove(pos);
        let Pending::Approval { action, .. } = req.pending else {
            return None;
        };
        if Instant::now() >= req.deadline
            || response.get("error").is_some()
            || response["result"]["action"] != "accept"
            || response["result"]["content"]["approve"] != true
        {
            return Some(error(&req.id, "approval_denied"));
        }
        self.perform(&req.id, action)
            .unwrap_or_else(|code| Some(error(&req.id, code)))
    }

    pub fn cancel(&mut self, id: &Value) -> Option<Value> {
        let pos = self.pending.iter().position(|r| r.id == *id)?;
        match self.pending.swap_remove(pos).pending {
            Pending::Read { .. } => None,
            Pending::Approval { token, .. } => Some(cancel_form(&token)),
        }
    }

    pub fn poll_interval(&self) -> Duration {
        let now = Instant::now();
        self.pending
            .iter()
            .fold(Duration::from_millis(10), |delay, req| {
                let left = req.deadline.saturating_duration_since(now);
                // Sample more often near the deadline, including sub-10 ms waits.
                delay.min(left.min((left / 2).max(Duration::from_millis(1))))
            })
    }

    pub fn poll(&mut self) -> Vec<Value> {
        let mut replies = Vec::new();
        self.pending.retain(|req| {
            let data = match &req.pending {
                Pending::Read { sid, pattern } => self
                    .sessions
                    .get_mut(sid)
                    .and_then(|s| s.capture(sid, Some((pattern, req.deadline)))),
                Pending::Approval { token, .. } if Instant::now() >= req.deadline => {
                    replies.push(cancel_form(token));
                    Some(json!({"code":"approval_timeout"}))
                }
                _ => None,
            };
            if let Some(data) = data {
                replies.push(result(&req.id, data));
                false
            } else {
                true
            }
        });
        replies
    }
}

fn cancel_form(token: &str) -> Value {
    json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":token}})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expired_form_cancels_prompt_and_ignores_late_approval() {
        let mut tools = Tools::new(BTreeMap::new()).unwrap();
        tools.pending.push(Request {
            id: json!(7),
            deadline: Instant::now(),
            pending: Pending::Approval {
                token: "prompt".into(),
                action: Action::Run("expired".into()),
            },
        });
        let replies = tools.poll();
        assert_eq!(replies.len(), 2);
        assert_eq!(replies[0], cancel_form("prompt"));
        assert_eq!(replies[1], error(&json!(7), "approval_timeout"));
        assert!(
            tools
                .approval(&json!({"id":"prompt","result":{
                    "action":"accept","content":{"approve":true}
                }}))
                .is_none()
        );
    }
}
