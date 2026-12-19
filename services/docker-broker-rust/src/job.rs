//! Plan runner payload transport without invoking Docker. Secret-bearing types
//! intentionally omit `Debug`, so callers cannot accidentally trace them.
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet},
    io,
};

use base64::{Engine as _, engine::general_purpose::STANDARD};
use serde_json::{Value, json};

pub struct JobContext {
    pub agent_env: BTreeMap<String, String>,
    pub token: String,
    pub worker_network: String,
    pub chat_network: String,
    pub workflows_volume: String,
    pub workspace_size: String,
    pub traced_parent: Option<String>,
}

pub struct AgentPlan {
    pub environment: BTreeMap<String, String>,
    pub user: Option<&'static str>,
    pub network: String,
    pub workflows_volume: Option<String>,
    pub tmpfs: BTreeMap<&'static str, String>,
    pub package_runtime: Value,
    pub project_credentials: Value,
    job: serde_json::Map<String, Value>,
    outputs: Option<Value>,
    has_files: bool,
}

#[derive(Default)]
pub struct MissingArtifacts {
    pub artcraft: BTreeSet<String>,
    pub packages: BTreeSet<String>,
}

pub struct JobPayload {
    pub env: String,
    pub archive: Option<PrivateArchive>,
}

pub struct PrivateArchive {
    bytes: Vec<u8>,
}

impl PrivateArchive {
    pub fn destination(&self) -> &'static str {
        "/tmp"
    }
    pub fn contents(&self) -> &[u8] {
        &self.bytes
    }
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(values) => !values.is_empty(),
        Value::Object(values) => !values.is_empty(),
    }
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

pub fn plan_job(job: Value, context: &JobContext) -> io::Result<AgentPlan> {
    let mut job = match job {
        Value::Object(fields) => fields,
        _ => return Err(invalid("agent job must be an object")),
    };
    let member = job.get("member_mode").is_some_and(truthy);
    if member {
        if job
            .get("agent_set")
            .is_some_and(|value| truthy(value) && value != "default")
        {
            return Err(invalid("This container environment is administrator-only"));
        }
        for field in [
            "packages",
            "package_runtime",
            "project_credentials",
            "artcraft",
        ] {
            job.insert(field.into(), json!([]));
        }
    }
    let chat = job.get("chat_id").is_some_and(truthy);
    let unprivileged = chat || member || job.get("project_ids").is_some_and(truthy);
    let package_runtime = job.remove("package_runtime").unwrap_or_else(|| json!([]));
    let project_credentials = job
        .remove("project_credentials")
        .unwrap_or_else(|| json!([]));
    let outputs = job.remove("output_publication");
    let gateway_token = job.remove("gateway_token");
    job.remove("_trace_context");
    let mut environment = context.agent_env.clone();
    environment.remove("AGENT_JOB");
    environment.remove("AGENT_JOB_FILE");
    if let Some(Value::String(token)) =
        gateway_token.filter(|v| v.as_str().is_some_and(|s| !s.is_empty()))
    {
        environment.insert("AGENT_GATEWAY_TOKEN".into(), token);
    }
    if let Some(trace) = &context.traced_parent {
        job.insert("_trace_context".into(), json!({"traceparent":trace}));
        environment.insert("TRACEPARENT".into(), trace.clone());
    }
    if chat || member {
        environment.remove("BACKEND_URL");
        environment.remove("INTERNAL_TOKEN");
    } else if !context.token.is_empty() {
        environment.insert("INTERNAL_TOKEN".into(), context.token.clone());
    }
    if member {
        environment.remove("OTEL_EXPORTER_OTLP_HEADERS");
        environment.insert("OTEL_SDK_DISABLED".into(), "true".into());
    }
    let mut tmpfs = BTreeMap::new();
    let user = if unprivileged {
        environment.insert("HOME".into(), "/workspace".into());
        environment.insert("PI_CODING_AGENT_DIR".into(), "/workspace/.pi-agent".into());
        tmpfs.insert("/projects", "size=1m,uid=10001,gid=10001".to_owned());
        tmpfs.insert(
            "/workspace",
            format!("size={},exec,uid=10001,gid=10001", context.workspace_size),
        );
        Some("10001:10001")
    } else {
        tmpfs.insert(
            "/workspace",
            format!("size={},exec", context.workspace_size),
        );
        None
    };

    let history_has_files = match job.get("history") {
        None => false,
        Some(Value::Array(history)) => history
            .iter()
            .any(|message| message.get("files").is_some_and(truthy)),
        Some(_) => return Err(invalid("agent history must be an array")),
    };
    let has_files = history_has_files || job.get("files").is_some_and(truthy);
    Ok(AgentPlan {
        environment,
        user,
        network: if chat || member {
            context.chat_network.clone()
        } else {
            context.worker_network.clone()
        },
        workflows_volume: (!member).then(|| context.workflows_volume.clone()),
        tmpfs,
        package_runtime,
        project_credentials,
        job,
        outputs: outputs.filter(truthy),
        has_files,
    })
}

impl AgentPlan {
    pub fn payload(&self, missing: &MissingArtifacts) -> io::Result<JobPayload> {
        let mut job = Cow::Borrowed(&self.job);
        if !missing.artcraft.is_empty() {
            let items = self.job["artcraft"]
                .as_array()
                .ok_or_else(|| invalid("Invalid ArtCraft runtime selection"))?;
            let retained = items
                .iter()
                .filter(|item| {
                    !item["app"]
                        .as_str()
                        .is_some_and(|app| missing.artcraft.contains(app))
                })
                .cloned()
                .collect();
            job.to_mut()
                .insert("artcraft".into(), Value::Array(retained));
        }
        let raw = serde_json::to_vec(&job)?;
        let mut entries = Vec::new();
        let env = if self.has_files || raw.len() > 32_000 {
            entries.push(("nautionette-job.json", raw));
            "AGENT_JOB_FILE=/tmp/nautionette-job.json".into()
        } else {
            format!("AGENT_JOB={}", STANDARD.encode(raw))
        };
        if !missing.packages.is_empty() {
            let items = self
                .package_runtime
                .as_array()
                .ok_or_else(|| invalid("Invalid package runtime configuration"))?;
            let retained: Vec<_> = items
                .iter()
                .filter(|item| {
                    !item["installation_id"]
                        .as_str()
                        .is_some_and(|id| missing.packages.contains(id))
                })
                .collect();
            if !retained.is_empty() {
                entries.push(("nautionette-packages.json", serde_json::to_vec(&retained)?));
            }
        } else if truthy(&self.package_runtime) {
            entries.push((
                "nautionette-packages.json",
                serde_json::to_vec(&self.package_runtime)?,
            ));
        }
        if let Some(outputs) = &self.outputs {
            entries.push(("nautionette-outputs.json", serde_json::to_vec(outputs)?));
        }
        let archive = if entries.is_empty() {
            None
        } else {
            let mut archive = tar::Builder::new(Vec::new());
            let owner = if self.user.is_some() { 10001 } else { 0 };
            for (name, data) in entries {
                let mut header = tar::Header::new_ustar();
                header.set_entry_type(tar::EntryType::Regular);
                header.set_mode(0o600);
                header.set_uid(owner);
                header.set_gid(owner);
                header.set_size(data.len() as u64);
                archive.append_data(&mut header, name, data.as_slice())?;
            }
            Some(PrivateArchive {
                bytes: archive.into_inner()?,
            })
        };
        Ok(JobPayload { env, archive })
    }
}
