//! Single-socket Compose backup & restore orchestration inside `docker-broker`.
//!
//! Security & operational invariants:
//! - Only `docker-broker` mounts `/var/run/docker.sock`.
//! - All volume reads/writes, SQLite `.backup()`, `tar | pigz | age --encrypt`,
//!   `age --decrypt | tar --extract`, and `tree-v1` verification run inside
//!   short-lived, socketless, networkless (`--network=none`) `backup-tools`
//!   helper containers spawned on demand by this module.
//! - The broker itself never mounts `backup-staging` or `backup-archives` —
//!   only `backup-control` (to verify backend admission `phase`/`job.json`/locks
//!   and write the tiny broker-owned journal/restore-status + post-restore
//!   schedule-pause marker).
//! - Recovery keys (`AGE-SECRET-KEY-1…`) are validated in memory and passed into
//!   the networkless helper container via a root-only `0700` `/tmp/helper-in`
//!   archive uploaded via `PUT /containers/{id}/archive?path=%2Ftmp` (unlinked
//!   immediately after read by `volume_helper.py`, and container force-removed
//!   on exit) — never in env vars, CLI args, or persistent volumes.
//! - Strictly scoped to this broker's own `com.docker.compose.project` label so
//!   staging and production can safely share one Docker host.
//! - Uses an internal maintenance fence (`Broker::maintenance_active()`) instead
//!   of stopping `docker-broker` itself: rejects new agent runs, worker restarts,
//!   package/artcraft installs, and image builds with 503 and pauses worker
//!   reconciliation while capture or restore is active.

use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    fs::{self, File},
    io::Write,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    sync::{
        Arc, LazyLock,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use axum::{
    Json,
    body::Bytes,
    extract::State,
    http::{Method, StatusCode},
    response::{IntoResponse, Response},
};
use chrono::{DateTime, Utc};
use futures_util::StreamExt;
use regex::Regex;
use rustix::{
    fs::{FlockOperation, Mode, OFlags, chown, flock, open as unix_open},
    io::Errno,
    process::{Gid, Uid, geteuid},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::time::{Instant, sleep};

use crate::{
    Broker, image_build::context_tar_and_hash, runtime, turns::RecoveryEngine, valid_docker_id,
};

const API: &str = "/v1.45";
const PROJECT_LABEL: &str = "com.docker.compose.project";
const SERVICE_LABEL: &str = "com.docker.compose.service";
const ONEOFF_LABEL: &str = "com.docker.compose.oneoff";
const DEPLOYMENT_LABEL: &str = "nautionette.deployment";
const HELPER_LABEL: &str = "denkzeug.backup.helper";
const APP_UID: u32 = 10001;
const JOURNAL_FILE: &str = ".broker-live-capture.json";
const RESTORE_STATUS_FILE: &str = ".broker-restore-status.json";
const PREPARED_META_FILE: &str = ".broker-prepared-restore.json";
const DEPLOYMENT_FILE: &str = ".broker-deployment";
const RECOVERY_MESSAGE: &str = "Restore requires operator recovery. Data may have been overwritten; the recovery journal and any staged snapshots were preserved. Keep writers offline and contact your server administrator.";
const NO_RESTART: &str = "no";

/// Writer services stopped during live capture (broker fences itself internally).
const STOP_FOR_CAPTURE: &[&str] = &[
    "worker",
    "agentgateway",
    "workflow-mcp",
    "temporal",
    "maxio",
    "postgres",
];
/// Reverse dependency order for restarting services after live capture.
const START_AFTER_CAPTURE: &[&str] = &[
    "postgres",
    "temporal",
    "maxio",
    "workflow-mcp",
    "agentgateway",
    "worker",
];
/// Stop order for in-UI restore: `backend` FIRST (double-SIGTERM expedite),
/// then all downstream writer services. Never stops `docker-broker` itself.
const STOP_FOR_RESTORE: &[&str] = &[
    "backend",
    "worker",
    "agentgateway",
    "workflow-mcp",
    "temporal",
    "maxio",
    "postgres",
];
/// Reverse dependency order for restarting services after restore.
const START_AFTER_RESTORE: &[&str] = &[
    "postgres",
    "temporal",
    "maxio",
    "workflow-mcp",
    "agentgateway",
    "worker",
    "backend",
];
/// All Compose services expected in a healthy Denkzeug stack.
const STACK_SERVICES: &[&str] = &[
    "backend",
    "docker-broker",
    "worker",
    "agentgateway",
    "workflow-mcp",
    "temporal",
    "maxio",
    "postgres",
];

/// Core datasets -> (compose service, mount destination inside that service).
const CORE_DATASETS: &[(&str, &str, &str)] = &[
    ("backend-data", "backend", "/data"),
    ("agentgateway-data", "agentgateway", "/data"),
    ("postgres-data", "postgres", "/var/lib/postgresql/data"),
    ("workflows", "backend", "/workflows"),
    ("artifacts", "backend", "/artifacts"),
    ("projects", "backend", "/projects"),
    ("chat-sessions", "backend", "/chat-sessions"),
    ("maxio-data", "maxio", "/data"),
];

const DYNAMIC_PREFIXES: &[&str] = &["nautionette-package-", "nautionette-artcraft-"];

static BACKUP_ID_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9a-f]{32}$").unwrap());
static AGE_SECRET_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}$").unwrap()
});
static AGE_RECIPIENT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$").unwrap());
static PACKAGE_ID_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:(?:pkgr|pkg|art)_)?[0-9a-f]{32}$").unwrap());
static RELEASE_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[a-zA-Z0-9.+_-]{1,100}$").unwrap());
static SHA256_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9a-f]{64}$").unwrap());
static PROJECT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[a-z0-9][a-z0-9_-]{0,99}$").unwrap());
static PG_MAJOR_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(\d+)\.").unwrap());

#[derive(Clone)]
pub struct BackupConfig {
    pub docker_self: String,
    pub project_override: Option<String>,
    pub control_dir: PathBuf,
    pub tools_context: PathBuf,
    pub tools_image_prefix: String,
    pub tools_image_override: Option<String>,
    pub staging_volume_override: Option<String>,
    pub archives_volume_override: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub(crate) struct BackupProgress {
    pub(crate) operation: String,
    pub(crate) job_id: Option<String>,
    pub(crate) stage: String,
    pub(crate) detail: String,
    pub(crate) current: Option<u64>,
    pub(crate) total: Option<u64>,
    pub(crate) dataset: Option<String>,
    pub(crate) bytes_done: Option<u64>,
    pub(crate) bytes_total: Option<u64>,
    pub(crate) updated_at: f64,
}

pub(crate) struct BackupState {
    /// Serializes exclusive backup/restore engine operations.
    pub(crate) op_lock: tokio::sync::Mutex<()>,
    /// Serializes on-demand `backup-tools` image build.
    pub(crate) tools_build_lock: tokio::sync::Mutex<()>,
    /// Internal maintenance fence: while `true`, broker refuses new agent runs,
    /// worker restarts, package/artcraft installs, and pauses reconciliation.
    pub(crate) maintenance: AtomicBool,
    /// Cached built/verified `backup-tools` image tag.
    pub(crate) tools_image: std::sync::Mutex<Option<String>>,
    /// Serializes atomic JSON writes to `.broker-restore-status.json`.
    pub(crate) status_io: std::sync::Mutex<()>,
    /// Live in-memory sub-step progress for the currently running backup/restore helper.
    pub(crate) progress: std::sync::Mutex<Option<BackupProgress>>,
}

impl Default for BackupState {
    fn default() -> Self {
        Self {
            op_lock: tokio::sync::Mutex::new(()),
            tools_build_lock: tokio::sync::Mutex::new(()),
            maintenance: AtomicBool::new(false),
            tools_image: std::sync::Mutex::new(None),
            status_io: std::sync::Mutex::new(()),
            progress: std::sync::Mutex::new(None),
        }
    }
}

struct MaintenanceGuard {
    broker: Arc<Broker>,
}

impl MaintenanceGuard {
    fn acquire(broker: &Arc<Broker>) -> Self {
        broker.backup.maintenance.store(true, Ordering::SeqCst);
        Self {
            broker: broker.clone(),
        }
    }
}

impl Drop for MaintenanceGuard {
    fn drop(&mut self) {
        self.broker
            .backup
            .maintenance
            .store(false, Ordering::SeqCst);
    }
}

#[derive(Debug)]
struct BackupError(String);

impl BackupError {
    fn new(msg: impl Into<String>) -> Self {
        Self(msg.into())
    }
}

type BResult<T> = Result<T, BackupError>;

#[derive(Clone, Debug)]
struct StackTopology {
    self_id: String,
    project: String,
    environment: String,
    release: String,
    postgres_image: String,
    staging_volume: String,
    archives_volume: String,
    members: HashMap<String, Value>,
    core_volumes: BTreeMap<String, String>,
    dynamic_volumes: BTreeMap<String, BTreeMap<String, String>>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct RecordedService {
    id: String,
    service: String,
    restart: String,
    grace: u64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct Journal {
    project: String,
    phase: String,
    services: Vec<RecordedService>,
    updated_at: f64,
    // Missing on older brokers, which could be applying data under `stopping`.
    #[serde(default)]
    operation: Option<String>,
    #[serde(default)]
    safety_snapshot: Option<String>,
}

impl Journal {
    fn safe_to_restart(&self) -> bool {
        match (self.operation.as_deref(), self.phase.as_str()) {
            (Some("capture" | "restore"), "stopping" | "restart_safe") => true,
            (None, "stopping") => !self.services.iter().any(|item| item.service == "backend"),
            _ => false,
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct PreparedRestore {
    token: String,
    snapshot_rel: String,
    manifest: Value,
    preview: Value,
    source_upload: Option<String>,
    created_at: f64,
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

fn now_rfc3339() -> String {
    DateTime::<Utc>::from(SystemTime::now()).to_rfc3339()
}

fn short_token(seed: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let digest = Sha256::digest(format!("{seed}-{nanos}").as_bytes());
    hex::encode(digest)[..32].to_owned()
}

fn extract_secret_key(raw: &str) -> BResult<String> {
    for line in raw.lines() {
        let stripped = line.trim();
        if stripped.is_empty() || stripped.starts_with('#') {
            continue;
        }
        if AGE_SECRET_RE.is_match(stripped) {
            return Ok(stripped.to_owned());
        }
    }
    Err(BackupError::new(
        "Enter a valid AGE-SECRET-KEY-1… recovery key.",
    ))
}

fn parse_env(container: &Value) -> HashMap<String, String> {
    container["Config"]["Env"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|v| v.as_str()?.split_once('='))
        .map(|(k, v)| (k.to_owned(), v.to_owned()))
        .collect()
}

fn service_of(container: &Value) -> &str {
    container["Config"]["Labels"][SERVICE_LABEL]
        .as_str()
        .unwrap_or("")
}

fn project_of(container: &Value) -> &str {
    container["Config"]["Labels"][PROJECT_LABEL]
        .as_str()
        .unwrap_or("")
}

fn restart_policy_string(container: &Value) -> String {
    let policy = &container["HostConfig"]["RestartPolicy"];
    let name = policy["Name"].as_str().unwrap_or("");
    let retries = policy["MaximumRetryCount"].as_u64().unwrap_or(0);
    if name == "on-failure" && retries > 0 {
        format!("on-failure:{retries}")
    } else if name.is_empty() {
        NO_RESTART.to_owned()
    } else {
        name.to_owned()
    }
}

fn restart_policy_json(policy: &str) -> Value {
    if let Some((name, count)) = policy.split_once(':')
        && let Ok(n) = count.parse::<u64>()
    {
        return json!({"Name": name, "MaximumRetryCount": n});
    }
    json!({"Name": policy, "MaximumRetryCount": 0})
}

fn is_running(container: &Value) -> bool {
    let state = &container["State"];
    state["Status"] == "running"
        && state["Running"] == true
        && state["Paused"].as_bool() != Some(true)
}

fn is_healthy(container: &Value) -> bool {
    let health = container["State"]["Health"]["Status"]
        .as_str()
        .unwrap_or("healthy");
    is_running(container) && health == "healthy"
}

fn unique_mount<'a>(container: &'a Value, dest: &str) -> BResult<&'a Value> {
    let matches: Vec<_> = container["Mounts"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|m| m["Destination"] == dest)
        .collect();
    if matches.len() != 1 {
        return Err(BackupError::new(format!("Expected unique mount at {dest}")));
    }
    Ok(matches[0])
}

fn dynamic_prefixes(namespace: &str) -> Vec<String> {
    let ns = &hex::encode(Sha256::digest(namespace.as_bytes()))[..12];
    DYNAMIC_PREFIXES
        .iter()
        .map(|prefix| format!("{prefix}{ns}-"))
        .collect()
}

pub(crate) fn valid_dynamic_labels(
    name: &str,
    labels: &BTreeMap<String, String>,
    namespace: &str,
) -> bool {
    let ns = &hex::encode(Sha256::digest(namespace.as_bytes()))[..12];
    if labels.get(DEPLOYMENT_LABEL).map(String::as_str) != Some(namespace) {
        return false;
    }
    if let Some(pkg) = labels.get("nautionette.package") {
        return PACKAGE_ID_RE.is_match(pkg)
            && name == format!("nautionette-package-{ns}-{pkg}")
            && labels.len() == 2;
    }
    let art = "nautionette.artcraft";
    let Some(art_id) = labels.get(art) else {
        return false;
    };
    if !BACKUP_ID_RE.is_match(art_id)
        || name != format!("nautionette-artcraft-{ns}-{art_id}")
        || labels.len() != 6
    {
        return false;
    }
    let (Some(app), Some(version), Some(arch), Some(sha256)) = (
        labels.get("nautionette.artcraft.app"),
        labels.get("nautionette.artcraft.version"),
        labels.get("nautionette.artcraft.arch"),
        labels.get("nautionette.artcraft.sha256"),
    ) else {
        return false;
    };
    if !RELEASE_RE.is_match(app)
        || !RELEASE_RE.is_match(version)
        || !matches!(arch.as_str(), "x86_64" | "aarch64")
        || !SHA256_RE.is_match(sha256)
    {
        return false;
    }
    // Match Python json.dumps(fields, sort_keys=True) formatting.
    let canonical = format!(
        r#"{{"app": "{app}", "arch": "{arch}", "sha256": "{sha256}", "version": "{version}"}}"#
    );
    let expected = &hex::encode(Sha256::digest(canonical.as_bytes()))[..32];
    expected == art_id
}

fn atomic_write_json(path: &Path, data: &Value, mode: u32, chown_app: bool) -> BResult<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|_| BackupError::new("Could not create backup control directory"))?;
    }
    let bytes = serde_json::to_vec(data)
        .map_err(|_| BackupError::new("Could not serialize backup state"))?;
    atomic_write_bytes(path, &bytes, mode, chown_app)
}

fn atomic_write_bytes(path: &Path, bytes: &[u8], mode: u32, chown_app: bool) -> BResult<()> {
    let tmp = path.with_file_name(format!(
        ".{}.tmp",
        path.file_name().and_then(|n| n.to_str()).unwrap_or("state")
    ));
    {
        let mut f =
            File::create(&tmp).map_err(|_| BackupError::new("Could not write backup state"))?;
        f.write_all(bytes)
            .map_err(|_| BackupError::new("Could not write backup state"))?;
        f.set_permissions(fs::Permissions::from_mode(mode))
            .map_err(|_| BackupError::new("Could not set backup state permissions"))?;
        if chown_app && geteuid().is_root() {
            rustix::fs::fchown(
                &f,
                Some(Uid::from_raw(APP_UID)),
                Some(Gid::from_raw(APP_UID)),
            )
            .map_err(|_| BackupError::new("Could not set backup state ownership"))?;
        }
        f.sync_all()
            .map_err(|_| BackupError::new("Could not flush backup state"))?;
    }
    fs::rename(&tmp, path).map_err(|_| BackupError::new("Could not commit backup state"))?;
    sync_control(path)
}

fn sync_control(path: &Path) -> BResult<()> {
    File::open(path.parent().expect("control file has a directory"))
        .and_then(|f| f.sync_all())
        .map_err(|_| BackupError::new("Could not flush the backup control directory"))
}

fn remove_control(path: &Path) -> BResult<()> {
    match fs::remove_file(path) {
        Ok(()) => sync_control(path),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err(BackupError::new("Could not remove backup control state")),
    }
}

fn present(path: &Path) -> bool {
    !matches!(fs::symlink_metadata(path), Err(err) if err.kind() == std::io::ErrorKind::NotFound)
}

fn read_journal(path: &Path) -> BResult<Option<Journal>> {
    match fs::read(path) {
        Ok(raw) => serde_json::from_slice(&raw)
            .map(Some)
            .map_err(|_| BackupError::new("Invalid backup recovery journal")),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound && !present(path) => Ok(None),
        Err(_) => Err(BackupError::new("Could not read backup recovery journal")),
    }
}

fn try_jobs_lock(dir: &Path) -> BResult<std::os::fd::OwnedFd> {
    let fd = unix_open(
        dir.join("jobs.lock"),
        OFlags::RDWR | OFlags::CREATE | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK,
        Mode::RUSR | Mode::WUSR,
    )
    .map_err(|_| BackupError::new("Could not access the backup job lock"))?;
    flock(&fd, FlockOperation::NonBlockingLockExclusive)
        .map_err(|_| BackupError::new("Another backup, restore, or deployment is active"))?;
    if geteuid().is_root() {
        rustix::fs::fchown(
            &fd,
            Some(Uid::from_raw(APP_UID)),
            Some(Gid::from_raw(APP_UID)),
        )
        .map_err(|_| BackupError::new("Could not share the backup job lock"))?;
    }
    Ok(fd)
}

/// A replay of an already-completed revision does not create a new controller,
/// so the native launcher takes the same on-volume reservation itself.
pub(crate) fn fence_replayed_deployment(dir: &Path, commit: &str, acquire: bool) -> Result<(), ()> {
    let marker = dir.join(DEPLOYMENT_FILE);
    if !acquire && !present(&marker) {
        return Ok(());
    }
    let _jobs = try_jobs_lock(dir).map_err(|_| ())?;
    if present(&marker) {
        if fs::read_to_string(&marker).map_err(|_| ())? != commit {
            return Err(());
        }
        return if acquire {
            Ok(())
        } else {
            remove_control(&marker).map_err(|_| ())
        };
    }
    if !acquire {
        return Ok(());
    }
    if fs::read(dir.join("phase")).map_err(|_| ())? != b"open" || present(&dir.join(JOURNAL_FILE)) {
        return Err(());
    }
    for (file, statuses) in [
        (
            "job.json",
            ["queued", "draining", "capturing", "packaging"].as_slice(),
        ),
        (RESTORE_STATUS_FILE, ["verifying", "applying"].as_slice()),
    ] {
        let path = dir.join(file);
        if present(&path) {
            let state = read_json_file(&path).ok_or(())?;
            if statuses.contains(&state["status"].as_str().ok_or(())?) {
                return Err(());
            }
        }
    }
    atomic_write_bytes(&marker, commit.as_bytes(), 0o600, false).map_err(|_| ())
}

fn read_json_file(path: &Path) -> Option<Value> {
    let raw = fs::read(path).ok()?;
    serde_json::from_slice(&raw).ok()
}

fn make_helper_input_tar(files: &[(&str, &[u8])]) -> BResult<Vec<u8>> {
    let mut builder = tar::Builder::new(Vec::new());
    let mut dir = tar::Header::new_ustar();
    dir.set_entry_type(tar::EntryType::Directory);
    dir.set_mode(0o700);
    dir.set_uid(0);
    dir.set_gid(0);
    dir.set_size(0);
    builder
        .append_data(&mut dir, "helper-in", std::io::empty())
        .map_err(|_| BackupError::new("Could not package helper payload"))?;
    for (filename, contents) in files {
        let mut header = tar::Header::new_ustar();
        header.set_entry_type(tar::EntryType::Regular);
        header.set_size(contents.len() as u64);
        header.set_mode(0o600);
        header.set_uid(0);
        header.set_gid(0);
        builder
            .append_data(&mut header, format!("helper-in/{filename}"), *contents)
            .map_err(|_| BackupError::new("Could not package helper payload"))?;
    }
    builder
        .into_inner()
        .map_err(|_| BackupError::new("Could not finalize helper payload"))
}

/// Keep the SQL on one line (single-user input framing) and treat both values
/// strictly as data, including quotes, backslashes and newlines in passwords.
fn postgres_restore_sql(user: &str, password: &str) -> String {
    format!(
        "DO $restore$ DECLARE target text := convert_from(decode('{}', 'hex'), 'UTF8'); \
         BEGIN IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = target AND rolcanlogin) \
         THEN RAISE EXCEPTION 'Destination PostgreSQL login role is missing from the backup'; END IF; \
         EXECUTE format('ALTER ROLE %I PASSWORD %L', target, convert_from(decode('{}', 'hex'), 'UTF8')); \
         END $restore$;\n",
        hex::encode(user),
        hex::encode(password),
    )
}

fn destination_postgres_sql(top: &StackTopology) -> BResult<String> {
    let env = |service| {
        top.members
            .values()
            .find(|row| service_of(row) == service)
            .map(parse_env)
            .unwrap_or_default()
    };
    let postgres = env("postgres");
    let temporal = env("temporal");
    let user = postgres.get("POSTGRES_USER").filter(|s| !s.is_empty());
    let password = postgres.get("POSTGRES_PASSWORD").filter(|s| !s.is_empty());
    match (user, password) {
        (Some(user), Some(password))
            if temporal.get("POSTGRES_USER") == Some(user)
                && temporal.get("POSTGRES_PWD") == Some(password) =>
        {
            Ok(postgres_restore_sql(user, password))
        }
        _ => Err(BackupError::new(
            "Destination PostgreSQL and Temporal must have matching configured credentials before restore",
        )),
    }
}

fn resolve_archive_mount_path(
    archive_id: Option<&str>,
    upload_name: Option<&str>,
) -> BResult<(String, Option<String>)> {
    match (archive_id, upload_name) {
        (Some(_), Some(_)) => Err(BackupError::new(
            "Specify either archive_id or upload_name, not both",
        )),
        (Some(id), None) => {
            if !BACKUP_ID_RE.is_match(id) {
                return Err(BackupError::new("Invalid archive ID"));
            }
            Ok((format!("/archives/denkzeug-{id}.tar.gz.age"), None))
        }
        (None, Some(name)) => {
            if name.contains('/')
                || name.contains('\\')
                || !name.starts_with(".restore-upload-")
                || !name.ends_with(".tar.gz.age")
            {
                return Err(BackupError::new("Invalid uploaded restore file"));
            }
            Ok((format!("/archives/{name}"), Some(name.to_owned())))
        }
        (None, None) => Err(BackupError::new("Missing archive reference")),
    }
}

impl Broker {
    /// Returns `true` when backup capture or restore holds the internal maintenance fence.
    pub(crate) fn maintenance_active(&self) -> bool {
        self.backup.maintenance.load(Ordering::SeqCst)
            || self
                .config
                .backup
                .as_ref()
                .is_some_and(|cfg| present(&cfg.control_dir.join(JOURNAL_FILE)))
    }

    pub(crate) fn backup_configured(&self) -> bool {
        self.config.backup.is_some()
    }

    #[allow(clippy::too_many_arguments)]
    fn set_progress(
        &self,
        operation: &str,
        job_id: Option<&str>,
        stage: &str,
        detail: impl Into<String>,
        current: Option<u64>,
        total: Option<u64>,
        dataset: Option<String>,
        bytes_done: Option<u64>,
        bytes_total: Option<u64>,
    ) {
        let mut guard = self.backup.progress.lock().unwrap();
        *guard = Some(BackupProgress {
            operation: operation.to_owned(),
            job_id: job_id.map(str::to_owned),
            stage: stage.to_owned(),
            detail: detail.into(),
            current,
            total,
            dataset,
            bytes_done,
            bytes_total,
            updated_at: now_secs(),
        });
    }

    fn clear_progress(&self) {
        *self.backup.progress.lock().unwrap() = None;
    }

    fn read_progress(&self) -> Option<BackupProgress> {
        self.backup.progress.lock().unwrap().clone()
    }

    fn apply_helper_progress_line(
        &self,
        line: &str,
        operation: &str,
        job_id: Option<&str>,
        mirror_restore_status: bool,
    ) {
        let Ok(val) = serde_json::from_str::<Value>(line) else {
            return;
        };
        if val["progress"] != true {
            return;
        }
        let stage = val["stage"].as_str().unwrap_or(operation);
        let detail = val["detail"].as_str().unwrap_or("").to_owned();
        if detail.is_empty() {
            return;
        }
        let current = val["current"].as_u64();
        let total = val["total"].as_u64();
        let dataset = val["dataset"].as_str().map(str::to_owned);
        let bytes_done = val["bytes_done"].as_u64();
        let bytes_total = val["bytes_total"].as_u64();
        self.set_progress(
            operation,
            job_id,
            stage,
            detail.clone(),
            current,
            total,
            dataset,
            bytes_done,
            bytes_total,
        );
        if mirror_restore_status {
            let _ = self.update_restore_status(json!({
                "stage": stage,
                "message": detail,
            }));
        }
    }

    /// Ensure the shared `backup-control` directory and initial `phase` file exist with uid 10001.
    pub(crate) fn provision_backup_control(&self) {
        let Some(cfg) = &self.config.backup else {
            return;
        };
        if fs::create_dir_all(&cfg.control_dir).is_err() {
            return;
        }
        let phase = cfg.control_dir.join("phase");
        if !present(&phase) {
            let initial = if present(&cfg.control_dir.join(JOURNAL_FILE)) {
                b"read-only".as_slice()
            } else {
                b"open"
            };
            if let Err(err) = atomic_write_bytes(&phase, initial, 0o600, true) {
                eprintln!("Could not provision backup admission: {}", err.0);
            }
        }
        let _ = fs::set_permissions(&cfg.control_dir, fs::Permissions::from_mode(0o700));
        if geteuid().is_root() {
            let _ = chown(
                &cfg.control_dir,
                Some(Uid::from_raw(APP_UID)),
                Some(Gid::from_raw(APP_UID)),
            );
        }
    }

    /// Reconcile before accepting backup requests or starting worker reconciliation.
    pub(crate) async fn recover_backup_on_startup(self: &Arc<Self>) {
        let Some(cfg) = &self.config.backup else {
            return;
        };
        let jobs = try_jobs_lock(&cfg.control_dir).ok();
        let journal_path = cfg.control_dir.join(JOURNAL_FILE);
        let status = self.read_restore_status();
        let job_path = cfg.control_dir.join("job.json");
        let job = read_json_file(&job_path);
        let interrupted_job = job.as_ref().is_some_and(|job| {
            matches!(
                job["status"].as_str(),
                Some("queued" | "draining" | "capturing" | "packaging")
            )
        });
        let interrupted_restore =
            matches!(status["status"].as_str(), Some("verifying" | "applying"));
        if !present(&journal_path) && !interrupted_job && !interrupted_restore {
            return;
        }

        let result = async {
            let project = self.backup_project().await?;
            self.remove_backup_helpers(&project).await?;
            if let Some(journal) = read_journal(&journal_path)? {
                if journal.project != project || !journal.safe_to_restart() {
                    return Err(BackupError::new(
                        "The backup journal does not authorize restarting writers",
                    ));
                }
                let restore = journal.operation.as_deref() == Some("restore");
                if restore {
                    atomic_write_bytes(&cfg.control_dir.join("phase"), b"open", 0o600, true)?;
                }
                self.start_recorded_services(
                    &journal.services,
                    if restore {
                        START_AFTER_RESTORE
                    } else {
                        START_AFTER_CAPTURE
                    },
                    true,
                    &project,
                )
                .await?;
            }
            Ok(())
        }
        .await;
        self.clear_progress();
        if let Err(err) = &result {
            eprintln!("Startup backup recovery: {}", err.0);
            if present(&journal_path) && (interrupted_restore || !interrupted_job) {
                let _ =
                    atomic_write_bytes(&cfg.control_dir.join("phase"), b"read-only", 0o600, true);
            }
        }
        if interrupted_restore || (result.is_err() && present(&journal_path) && !interrupted_job) {
            let (status, stage, message) = if result.is_err() {
                ("failed", "recovery_required", RECOVERY_MESSAGE)
            } else if status["status"] == "verifying" {
                (
                    "verify_failed",
                    "interrupted",
                    "Archive verification was interrupted. Verify the archive again.",
                )
            } else {
                (
                    "failed",
                    "interrupted",
                    "Restore was interrupted. Verify the system and the archive before retrying.",
                )
            };
            let _ = self.update_restore_status(json!({"status": status, "stage": stage, "message": message, "error": message, "finished_at": now_secs(), "preview": null}));
        }
        if let Some(mut job) = job.filter(|_| interrupted_job && jobs.is_some()) {
            job["status"] = json!("failed");
            job["stage_started_at"] = json!(now_secs());
            job["message"] = json!(if result.is_ok()
                && fs::read(cfg.control_dir.join("phase")).is_ok_and(|v| v == b"open")
            {
                "Backup was interrupted before publication."
            } else {
                "Backup was interrupted; the maintenance hold must be reconciled."
            });
            if let Err(err) = atomic_write_json(&job_path, &job, 0o600, true) {
                eprintln!("Could not reconcile interrupted backup job: {}", err.0);
            }
        }
    }

    async fn backup_project(&self) -> BResult<String> {
        let cfg = self.backup_cfg()?;
        let own = self
            .all_container_rows()
            .await?
            .into_iter()
            .find(|row| {
                service_of(row) == "docker-broker"
                    && (row["Id"]
                        .as_str()
                        .is_some_and(|id| id.starts_with(&cfg.docker_self))
                        || row["Name"]
                            .as_str()
                            .is_some_and(|name| name.trim_start_matches('/') == cfg.docker_self)
                        || row["Config"]["Hostname"] == cfg.docker_self)
            })
            .ok_or_else(|| BackupError::new("Could not inspect backup broker identity"))?;
        let project = cfg
            .project_override
            .as_deref()
            .unwrap_or_else(|| project_of(&own));
        if service_of(&own) != "docker-broker"
            || !PROJECT_RE.is_match(project)
            || project_of(&own) != project
        {
            return Err(BackupError::new(
                "Cannot verify the backup broker's Compose project",
            ));
        }
        Ok(project.to_owned())
    }

    async fn remove_backup_helpers(&self, project: &str) -> BResult<()> {
        for row in self.all_container_rows().await? {
            if project_of(&row) == project && row["Config"]["Labels"][HELPER_LABEL] == "true" {
                let id = row["Id"]
                    .as_str()
                    .ok_or_else(|| BackupError::new("Invalid backup helper identity"))?;
                self.force_remove(id)
                    .await
                    .map_err(|_| BackupError::new("Could not stop an interrupted backup helper"))?;
            }
        }
        Ok(())
    }

    fn require_no_deployment(&self) -> BResult<()> {
        let cfg = self.backup_cfg()?;
        if present(&cfg.control_dir.join(DEPLOYMENT_FILE)) {
            return Err(BackupError::new(
                "A deployment is in progress or needs reconciliation",
            ));
        }
        Ok(())
    }

    fn admit_restore(&self) -> BResult<std::os::fd::OwnedFd> {
        let cfg = self.backup_cfg()?;
        let jobs = try_jobs_lock(&cfg.control_dir)?;
        self.require_no_deployment()?;
        if present(&cfg.control_dir.join(JOURNAL_FILE))
            || fs::read(cfg.control_dir.join("phase")).ok().as_deref() != Some(b"open")
        {
            return Err(BackupError::new(
                "An interrupted backup or restore requires recovery",
            ));
        }
        if read_json_file(&cfg.control_dir.join("job.json")).is_some_and(|job| {
            matches!(
                job["status"].as_str(),
                Some("queued" | "draining" | "capturing" | "packaging")
            )
        }) {
            return Err(BackupError::new("A backup is queued"));
        }
        Ok(jobs)
    }

    fn backup_cfg(&self) -> BResult<&BackupConfig> {
        self.config.backup.as_ref().ok_or_else(|| {
            BackupError::new("Backup orchestration is not configured on this broker")
        })
    }

    // --------------------------------------------------------- Docker helpers

    async fn inspect_container_opt(&self, id: &str) -> BResult<Option<Value>> {
        let (status, value) = self
            .docker_json(
                Method::GET,
                &format!("{API}/containers/{id}/json"),
                Value::Null,
                self.config.deadline,
            )
            .await
            .map_err(|_| BackupError::new("Could not inspect Docker container"))?;
        match status {
            StatusCode::OK => Ok(Some(value)),
            StatusCode::NOT_FOUND => Ok(None),
            _ => Err(BackupError::new("Docker container inspect failed")),
        }
    }

    async fn inspect_container_req(&self, id: &str) -> BResult<Value> {
        self.inspect_container_opt(id)
            .await?
            .ok_or_else(|| BackupError::new("Docker container disappeared during operation"))
    }

    /// List and inspect every container on the Docker host, tolerating short-lived
    /// containers that vanish between list and inspect on a shared host.
    async fn all_container_rows(&self) -> BResult<Vec<Value>> {
        for _ in 0..5 {
            let raw = self
                .docker_get(&format!("{API}/containers/json?all=true"), 16 * 1024 * 1024)
                .await
                .map_err(|_| BackupError::new("Could not list Docker containers"))?;
            let summaries: Vec<Value> = serde_json::from_slice(&raw)
                .map_err(|_| BackupError::new("Invalid Docker container list"))?;
            let mut rows = Vec::with_capacity(summaries.len());
            let mut vanished = false;
            for item in summaries {
                let Some(id) = item["Id"].as_str().filter(|v| valid_docker_id(v)) else {
                    continue;
                };
                match self.inspect_container_opt(id).await? {
                    Some(info) => rows.push(info),
                    None => {
                        vanished = true;
                        break;
                    }
                }
            }
            if !vanished {
                return Ok(rows);
            }
            sleep(Duration::from_millis(100)).await;
        }
        Err(BackupError::new(
            "Docker container inventory did not stabilize",
        ))
    }

    async fn list_volumes_all(&self) -> BResult<Vec<Value>> {
        let raw = self
            .docker_get(&format!("{API}/volumes"), 16 * 1024 * 1024)
            .await
            .map_err(|_| BackupError::new("Could not list Docker volumes"))?;
        let parsed: Value = serde_json::from_slice(&raw)
            .map_err(|_| BackupError::new("Invalid Docker volume list"))?;
        Ok(parsed["Volumes"].as_array().cloned().unwrap_or_default())
    }

    async fn update_restart_policy(&self, id: &str, policy: &str) -> BResult<()> {
        let (status, _) = self
            .docker_json(
                Method::POST,
                &format!("{API}/containers/{id}/update"),
                json!({"RestartPolicy": restart_policy_json(policy)}),
                self.config.deadline,
            )
            .await
            .map_err(|_| BackupError::new("Could not update container restart policy"))?;
        if !status.is_success() {
            return Err(BackupError::new("Docker rejected restart policy update"));
        }
        Ok(())
    }

    async fn signal_container(&self, id: &str, signal: &str) -> BResult<()> {
        let query = form_urlencoded::Serializer::new(String::new())
            .append_pair("signal", signal)
            .finish();
        let (status, _) = self
            .docker_request(
                Method::POST,
                &format!("{API}/containers/{id}/kill?{query}"),
                1024,
            )
            .await
            .map_err(|_| BackupError::new("Could not signal container"))?;
        if matches!(
            status,
            StatusCode::NO_CONTENT | StatusCode::NOT_FOUND | StatusCode::CONFLICT
        ) {
            Ok(())
        } else {
            Err(BackupError::new("Docker container signal failed"))
        }
    }

    async fn stop_container(&self, id: &str, grace_seconds: u64) -> BResult<()> {
        let (status, _) = self
            .docker_payload(
                Method::POST,
                &format!("{API}/containers/{id}/stop?t={grace_seconds}"),
                Bytes::new(),
                None,
                1024,
                Duration::from_secs(grace_seconds.saturating_add(45)),
            )
            .await
            .map_err(|_| BackupError::new("Docker container stop timed out or failed"))?;
        if matches!(
            status,
            StatusCode::NO_CONTENT | StatusCode::NOT_MODIFIED | StatusCode::NOT_FOUND
        ) {
            Ok(())
        } else {
            Err(BackupError::new("Docker container stop failed"))
        }
    }

    async fn start_container(&self, id: &str) -> BResult<()> {
        let (status, _) = self
            .docker_payload(
                Method::POST,
                &format!("{API}/containers/{id}/start"),
                Bytes::new(),
                None,
                1024,
                Duration::from_secs(120),
            )
            .await
            .map_err(|_| BackupError::new("Docker container start failed"))?;
        if matches!(status, StatusCode::NO_CONTENT | StatusCode::NOT_MODIFIED) {
            Ok(())
        } else {
            Err(BackupError::new("Docker container start failed"))
        }
    }

    // --------------------------------------------------- backup-tools image

    /// Ensure the socketless `backup-tools` helper image exists locally, building it
    /// once per content fingerprint from the bundled `/backup-tools-context`.
    async fn ensure_backup_tools_image(&self) -> BResult<String> {
        let cfg = self.backup_cfg()?;
        if let Some(override_img) = &cfg.tools_image_override {
            return Ok(override_img.clone());
        }
        let cached = self.backup.tools_image.lock().unwrap().clone();
        if let Some(cached) = cached
            && self.has_image(&cached).await
        {
            return Ok(cached);
        }
        let _guard = self.backup.tools_build_lock.lock().await;
        let cached = self.backup.tools_image.lock().unwrap().clone();
        if let Some(cached) = cached
            && self.has_image(&cached).await
        {
            return Ok(cached);
        }
        let context_dir = cfg.tools_context.clone();
        let (tar_bytes, hash) =
            tokio::task::spawn_blocking(move || context_tar_and_hash(&context_dir))
                .await
                .map_err(|_| BackupError::new("Could not package backup-tools build context"))?
                .map_err(|_| {
                    BackupError::new("Backup helper build context is missing or unreadable")
                })?;
        let tag = format!("{}:{hash}", cfg.tools_image_prefix);
        if self.has_image(&tag).await {
            *self.backup.tools_image.lock().unwrap() = Some(tag.clone());
            return Ok(tag);
        }
        let flags = form_urlencoded::Serializer::new(String::new())
            .append_pair("t", &tag)
            .append_pair("version", "1")
            .append_pair("pull", "false")
            .append_pair("rm", "true")
            .finish();
        let headers = crate::registry::build_headers(
            self.config.docker_config.as_deref(),
            crate::request_headers(Some("application/x-tar"))
                .map_err(|_| BackupError::new("Invalid build headers"))?,
        )
        .await
        .map_err(|_| BackupError::new("Could not prepare Docker build authentication"))?;
        let (status, body) = self
            .docker_payload_with_headers(
                Method::POST,
                &format!("{API}/build?{flags}"),
                tar_bytes.into(),
                headers,
                16 * 1024 * 1024,
                Duration::from_secs(900),
            )
            .await
            .map_err(|_| BackupError::new("Building backup-tools helper image failed"))?;
        if status != StatusCode::OK
            || !crate::image_build::image_messages_succeeded(&body)
            || !self.has_image(&tag).await
        {
            return Err(BackupError::new(
                "Building backup-tools helper image failed",
            ));
        }
        *self.backup.tools_image.lock().unwrap() = Some(tag.clone());
        Ok(tag)
    }

    // --------------------------------------------------- stack topology

    async fn discover_topology(&self) -> BResult<(StackTopology, Vec<Value>)> {
        let cfg = self.backup_cfg()?;
        let rows = self.all_container_rows().await?;

        // Identify ourselves (docker-broker) via BROKER_DOCKER_SELF / HOSTNAME or label fallback.
        let own = rows
            .iter()
            .find(|r| {
                r["Id"].as_str() == Some(cfg.docker_self.as_str())
                    || r["Id"]
                        .as_str()
                        .is_some_and(|id| id.starts_with(&cfg.docker_self))
                    || r["Name"]
                        .as_str()
                        .is_some_and(|n| n.trim_start_matches('/') == cfg.docker_self)
                    || r["Config"]["Hostname"].as_str() == Some(cfg.docker_self.as_str())
            })
            .or_else(|| {
                rows.iter().find(|r| {
                    service_of(r) == "docker-broker"
                        && cfg
                            .project_override
                            .as_deref()
                            .is_none_or(|p| project_of(r) == p)
                })
            })
            .ok_or_else(|| {
                BackupError::new("Could not inspect docker-broker container identity")
            })?;

        let self_id = own["Id"]
            .as_str()
            .filter(|id| valid_docker_id(id))
            .ok_or_else(|| BackupError::new("Invalid docker-broker container ID"))?
            .to_owned();
        let project = cfg
            .project_override
            .clone()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| project_of(own).to_owned());
        if !PROJECT_RE.is_match(&project) {
            return Err(BackupError::new(
                "Broker is missing a valid Compose project label",
            ));
        }

        let mut groups: HashMap<String, Vec<&Value>> = HashMap::new();
        for row in &rows {
            if project_of(row) != project {
                continue;
            }
            if row["Config"]["Labels"][ONEOFF_LABEL]
                .as_str()
                .is_some_and(|v| v.eq_ignore_ascii_case("true"))
            {
                continue;
            }
            let svc = service_of(row);
            if STACK_SERVICES.contains(&svc) {
                groups.entry(svc.to_owned()).or_default().push(row);
            }
        }
        let missing: Vec<_> = STACK_SERVICES
            .iter()
            .copied()
            .filter(|svc| !groups.contains_key(*svc))
            .collect();
        let bad_multi = groups
            .iter()
            .any(|(svc, list)| svc != "worker" && list.len() != 1);
        if !missing.is_empty() || bad_multi {
            let suffix = if missing.is_empty() {
                String::new()
            } else {
                format!(" (missing: {})", missing.join(", "))
            };
            return Err(BackupError::new(format!(
                "Expected one complete Compose stack for project {project}{suffix}"
            )));
        }

        let members: HashMap<String, Value> = groups
            .values()
            .flatten()
            .filter_map(|r| Some((r["Id"].as_str()?.to_owned(), (*r).clone())))
            .collect();

        let backend = groups["backend"][0];
        let env = parse_env(backend);
        let environment = env
            .get("APP_ENVIRONMENT")
            .cloned()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "production".to_owned());
        let release = env
            .get("APP_RELEASE_TAG")
            .filter(|s| !s.is_empty())
            .or_else(|| env.get("APP_VERSION").filter(|s| !s.is_empty()))
            .cloned()
            .unwrap_or_else(|| "dev".to_owned());

        // Resolve core dataset volumes.
        let mut core_volumes = BTreeMap::new();
        let mut seen_vols = BTreeSet::new();
        for (key, svc, dest) in CORE_DATASETS {
            let mount = unique_mount(groups[*svc][0], dest)?;
            if mount["Type"] != "volume" || mount["RW"] != true {
                return Err(BackupError::new(format!(
                    "Dataset {key} must be a writable named volume"
                )));
            }
            let name = mount["Name"]
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or_else(|| BackupError::new(format!("Dataset {key} is missing a volume name")))?
                .to_owned();
            seen_vols.insert(name.clone());
            core_volumes.insert((*key).to_owned(), name);
        }
        if seen_vols.len() != CORE_DATASETS.len() {
            return Err(BackupError::new(
                "Core datasets unexpectedly share a volume",
            ));
        }

        // Resolve archives volume from backend's BACKUP_SCRATCH_DIR mount (exact Coolify-scoped volume!).
        let archives_volume = if let Some(v) = &cfg.archives_volume_override {
            v.clone()
        } else {
            let scratch_dest = env
                .get("BACKUP_SCRATCH_DIR")
                .map(String::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or("/var/lib/denkzeug-backup/archives");
            let mount = unique_mount(backend, scratch_dest)?;
            if mount["Type"] != "volume" || mount["RW"] != true {
                return Err(BackupError::new(
                    "Backend backup archives mount must be a writable named volume",
                ));
            }
            mount["Name"]
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or_else(|| BackupError::new("Could not determine backup archives volume name"))?
                .to_owned()
        };

        // Ensure the private staging volume for this project exists (created on demand with project labels).
        let staging_volume = if let Some(v) = &cfg.staging_volume_override {
            v.clone()
        } else {
            let name = format!("{project}_backup-staging");
            if self
                .inspect_volume(&name)
                .await
                .map_err(|_| BackupError::new("Could not inspect backup staging volume"))?
                .is_none()
            {
                let labels = json!({
                    (PROJECT_LABEL): project,
                    "com.docker.compose.volume": "backup-staging",
                });
                self.create_volume(&name, &labels)
                    .await
                    .map_err(|_| BackupError::new("Could not create backup staging volume"))?;
            }
            name
        };

        // Discover broker-managed dynamic package/artcraft volumes for this exact deployment namespace.
        let namespace = core_volumes["workflows"].clone();
        let prefixes = dynamic_prefixes(&namespace);
        let core_keys: BTreeSet<&str> = CORE_DATASETS.iter().map(|(k, _, _)| *k).collect();
        let mut dynamic_volumes = BTreeMap::new();
        for vol in self.list_volumes_all().await? {
            let Some(vname) = vol["Name"].as_str() else {
                continue;
            };
            if core_keys.contains(vname) {
                continue;
            }
            let labels_map: BTreeMap<String, String> = vol["Labels"]
                .as_object()
                .into_iter()
                .flatten()
                .filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_owned())))
                .collect();
            let candidate = labels_map.get(DEPLOYMENT_LABEL).map(String::as_str)
                == Some(namespace.as_str())
                || prefixes.iter().any(|p| vname.starts_with(p));
            if candidate && valid_dynamic_labels(vname, &labels_map, &namespace) {
                dynamic_volumes.insert(vname.to_owned(), labels_map);
            }
        }

        let postgres_image = groups["postgres"][0]["Image"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| BackupError::new("Could not inspect PostgreSQL image ID"))?
            .to_owned();

        Ok((
            StackTopology {
                self_id,
                project,
                environment,
                release,
                postgres_image,
                staging_volume,
                archives_volume,
                members,
                core_volumes,
                dynamic_volumes,
            },
            rows,
        ))
    }

    fn assert_no_foreign_writers(&self, top: &StackTopology, rows: &[Value]) -> BResult<()> {
        let mut protected: BTreeSet<&str> = top.core_volumes.values().map(String::as_str).collect();
        for name in top.dynamic_volumes.keys() {
            protected.insert(name.as_str());
        }
        let workflow_ns = top.core_volumes["workflows"].as_str();
        for row in rows {
            let cid = row["Id"].as_str().unwrap_or("");
            if top.members.contains_key(cid) || cid == top.self_id {
                continue;
            }
            if row["State"]["Status"] == "exited" && restart_policy_string(row) == NO_RESTART {
                continue;
            }
            let labels = &row["Config"]["Labels"];
            if labels[HELPER_LABEL] == "true" && project_of(row) == top.project {
                return Err(BackupError::new(
                    "A backup helper from an earlier operation is still active",
                ));
            }
            if labels[DEPLOYMENT_LABEL] == workflow_ns {
                return Err(BackupError::new(
                    "An agent container for this instance is still running",
                ));
            }
            if project_of(row) == top.project && service_of(row) == "temporal-schema" {
                return Err(BackupError::new(
                    "A Temporal schema migration container is still running",
                ));
            }
            for mount in row["Mounts"].as_array().into_iter().flatten() {
                if let Some(name) = mount["Name"].as_str()
                    && protected.contains(name)
                {
                    let display = row["Name"]
                        .as_str()
                        .unwrap_or_else(|| &cid[..cid.len().min(12)]);
                    return Err(BackupError::new(format!(
                        "Another running container ({display}) mounts a stack data volume"
                    )));
                }
            }
        }
        Ok(())
    }

    /// Wait briefly for any in-flight broker turns to drain once the maintenance fence is active.
    async fn wait_for_active_turns(&self, timeout_secs: u64) -> BResult<()> {
        let deadline = Instant::now() + Duration::from_secs(timeout_secs);
        loop {
            if self.turns.inventory("").is_empty() {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(BackupError::new(
                    "Active agent turns did not finish before backup/restore",
                ));
            }
            sleep(Duration::from_millis(250)).await;
        }
    }

    fn verify_backend_admission(&self, job_id: &str, check_leases: bool) -> BResult<()> {
        let cfg = self.backup_cfg()?;
        let phase = fs::read(cfg.control_dir.join("phase"))
            .map_err(|_| BackupError::new("Could not read backend backup admission phase"))?;
        if phase != b"read-only" {
            return Err(BackupError::new(
                "Backend has not entered read-only admission",
            ));
        }
        let job_raw = fs::read(cfg.control_dir.join("job.json"))
            .map_err(|_| BackupError::new("Could not read backend backup job state"))?;
        let job: Value = serde_json::from_slice(&job_raw)
            .map_err(|_| BackupError::new("Invalid backend backup job state"))?;
        if job["id"].as_str() != Some(job_id)
            || (check_leases && job["status"].as_str() != Some("capturing"))
        {
            return Err(BackupError::new(
                "Backend admission belongs to another job or phase",
            ));
        }
        if check_leases {
            for name in ["coordinator.lock", "work.lock", "mutation.lock"] {
                let fd = unix_open(
                    cfg.control_dir.join(name),
                    OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
                    Mode::empty(),
                )
                .map_err(|_| BackupError::new(format!("Missing backend lease {name}")))?;
                match flock(&fd, FlockOperation::NonBlockingLockShared) {
                    Err(Errno::WOULDBLOCK) => continue,
                    Ok(()) => {
                        let _ = flock(&fd, FlockOperation::Unlock);
                        return Err(BackupError::new(format!(
                            "Backend has not acquired exclusive lease {name}"
                        )));
                    }
                    Err(_) => {
                        return Err(BackupError::new(format!(
                            "Could not verify backend lease {name}"
                        )));
                    }
                }
            }
        }
        Ok(())
    }

    // --------------------------------------------------- helper container runner

    /// Stream Docker's non-TTY stderr frames from a running helper container and update
    /// in-memory `BackupProgress` as structured JSON progress lines arrive.
    async fn follow_helper_stderr(
        &self,
        id: &str,
        operation: &str,
        job_id: Option<&str>,
        mirror_restore_status: bool,
    ) {
        let Ok(response) = self
            .docker_open(
                Method::GET,
                &format!("{API}/containers/{id}/logs?follow=true&stdout=false&stderr=true"),
                Bytes::new(),
                None,
            )
            .await
        else {
            return;
        };
        if response.status() != StatusCode::OK {
            return;
        }
        let mut stream = response.into_body().into_data_stream();
        let mut header = [0u8; 8];
        let mut header_len = 0usize;
        let mut remaining = 0usize;
        let mut stream_type = 0u8;
        let mut line_buf: Vec<u8> = Vec::new();
        while let Some(Ok(chunk)) = stream.next().await {
            let mut bytes: &[u8] = &chunk;
            while !bytes.is_empty() {
                if remaining == 0 {
                    let take = (8 - header_len).min(bytes.len());
                    header[header_len..header_len + take].copy_from_slice(&bytes[..take]);
                    header_len += take;
                    bytes = &bytes[take..];
                    if header_len < 8 {
                        break;
                    }
                    if !matches!(header[0], 1 | 2) || header[1..4] != [0, 0, 0] {
                        return;
                    }
                    stream_type = header[0];
                    remaining =
                        u32::from_be_bytes([header[4], header[5], header[6], header[7]]) as usize;
                    header_len = 0;
                    continue;
                }
                let take = remaining.min(bytes.len());
                if stream_type == 2 {
                    let mut slice = &bytes[..take];
                    while !slice.is_empty() {
                        if let Some(pos) = slice.iter().position(|&b| b == b'\n') {
                            if line_buf.len() + pos <= 16 * 1024 {
                                line_buf.extend_from_slice(&slice[..pos]);
                                if let Ok(line) = std::str::from_utf8(&line_buf) {
                                    self.apply_helper_progress_line(
                                        line.trim(),
                                        operation,
                                        job_id,
                                        mirror_restore_status,
                                    );
                                }
                            }
                            line_buf.clear();
                            slice = &slice[pos + 1..];
                        } else {
                            if line_buf.len() + slice.len() <= 16 * 1024 {
                                line_buf.extend_from_slice(slice);
                            } else {
                                line_buf.clear();
                            }
                            break;
                        }
                    }
                }
                remaining -= take;
                bytes = &bytes[take..];
            }
        }
        if !line_buf.is_empty()
            && let Ok(line) = std::str::from_utf8(&line_buf)
        {
            self.apply_helper_progress_line(line.trim(), operation, job_id, mirror_restore_status);
        }
    }

    /// Run a short-lived, socketless, networkless (`--network=none`) `backup-tools` helper
    /// container and parse its JSON stdout response.
    ///
    /// If `ephemeral_files` is provided, each `(filename, bytes)` pair is copied into
    /// `/tmp/helper-in/<filename>` via `PUT /containers/{id}/archive?path=%2Ftmp` BEFORE
    /// starting the container (never in env vars, CLI args, or persistent volumes).
    #[allow(clippy::too_many_arguments)]
    async fn run_backup_helper(
        self: &Arc<Self>,
        project: &str,
        staging_volume: &str,
        archives_volume: Option<(&str, bool)>,
        volume_map: &BTreeMap<String, String>,
        volumes_readonly: bool,
        cmd_args: Vec<String>,
        ephemeral_files: &[(&str, &[u8])],
        timeout_secs: u64,
        progress_ctx: Option<(&str, Option<&str>, bool)>,
    ) -> BResult<Value> {
        let image = self.ensure_backup_tools_image().await?;
        let mut mounts = vec![json!({
            "Type": "volume",
            "Source": staging_volume,
            "Target": "/staging",
            "ReadOnly": false,
        })];
        if let Some((arch_vol, arch_ro)) = archives_volume {
            mounts.push(json!({
                "Type": "volume",
                "Source": arch_vol,
                "Target": "/archives",
                "ReadOnly": arch_ro,
            }));
        }
        for (key, vol_name) in volume_map {
            mounts.push(json!({
                "Type": "volume",
                "Source": vol_name,
                "Target": format!("/volumes/{key}"),
                "ReadOnly": volumes_readonly,
            }));
        }

        let host_config = json!({
            "Mounts": mounts,
            "NetworkMode": "none",
            "SecurityOpt": ["no-new-privileges:true"],
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "4m", "max-file": "1"}},
        });

        let body = json!({
            "Image": image,
            "Cmd": cmd_args,
            "Labels": {
                (PROJECT_LABEL): project,
                (ONEOFF_LABEL): "True",
                (HELPER_LABEL): "true",
            },
            "HostConfig": host_config,
        });

        let id = self
            .create_helper(body)
            .await
            .map_err(|_| BackupError::new("Could not create backup helper container"))?;

        let result = async {
            if !ephemeral_files.is_empty() {
                // Upload into `/tmp` (which always exists in the image rootfs and is NOT
                // shadowed by a runtime-only tmpfs mount) as a root-only 0700 `helper-in/`
                // directory; the container is force-removed immediately on exit and
                // `volume_helper.py` unlinks secret files right after reading them.
                self.upload_helper_input(&id, ephemeral_files).await?;
            }
            self.start_container(&id).await?;
            let log_follower = progress_ctx.map(|(op, job_id, mirror)| {
                let broker = self.clone();
                let cid = id.clone();
                let op_owned = op.to_owned();
                let jid_owned = job_id.map(str::to_owned);
                tokio::spawn(async move {
                    broker
                        .follow_helper_stderr(&cid, &op_owned, jid_owned.as_deref(), mirror)
                        .await;
                })
            });
            let wait_result = self
                .docker_json(
                    Method::POST,
                    &format!("{API}/containers/{id}/wait?condition=not-running"),
                    Value::Null,
                    Duration::from_secs(timeout_secs),
                )
                .await
                .map_err(|_| BackupError::new("Backup helper timed out"));
            if let Some(mut handle) = log_follower {
                if tokio::time::timeout(Duration::from_secs(2), &mut handle)
                    .await
                    .is_err()
                {
                    handle.abort();
                    let _ = handle.await;
                }
            }
            let (status, wait_res) = wait_result?;
            if status != StatusCode::OK {
                return Err(BackupError::new("Could not observe backup helper exit"));
            }
            let exit_code = wait_res["StatusCode"]
                .as_i64()
                .ok_or_else(|| BackupError::new("Invalid backup helper exit status"))?;
            let logs = self
                .docker_get(
                    &format!("{API}/containers/{id}/logs?stdout=true&stderr=true"),
                    4 * 1024 * 1024,
                )
                .await
                .map_err(|_| BackupError::new("Could not read backup helper output"))?;
            let stdout = runtime::raw_docker_payload(&logs, 1).unwrap_or_default();
            let stderr = runtime::raw_docker_payload(&logs, 2).unwrap_or_default();

            if exit_code != 0 {
                let mut msg = format!("Backup helper failed (exit {exit_code})");
                for line in stderr.lines().rev() {
                    if let Ok(parsed) = serde_json::from_str::<Value>(line)
                        && let Some(err) = parsed["error"].as_str()
                        && !err.is_empty()
                    {
                        msg = err.to_owned();
                        break;
                    }
                }
                return Err(BackupError::new(msg));
            }

            let last_line = stdout
                .lines()
                .rev()
                .find(|l| !l.trim().is_empty())
                .ok_or_else(|| BackupError::new("Backup helper produced no output"))?;
            let parsed: Value = serde_json::from_str(last_line)
                .map_err(|_| BackupError::new("Invalid JSON response from backup helper"))?;
            if parsed["ok"] != true {
                let err = parsed["error"]
                    .as_str()
                    .unwrap_or("Backup helper rejected operation");
                return Err(BackupError::new(err));
            }
            Ok(parsed)
        }
        .await;

        self.force_remove(&id)
            .await
            .map_err(|_| BackupError::new("Could not remove the backup helper"))?;
        result
    }

    async fn upload_helper_input(&self, id: &str, files: &[(&str, &[u8])]) -> BResult<()> {
        let data = make_helper_input_tar(files)?;
        let (status, _) = self
            .docker_payload(
                Method::PUT,
                &format!("{API}/containers/{id}/archive?path=%2Ftmp"),
                data.into(),
                Some("application/x-tar"),
                1024,
                self.config.deadline,
            )
            .await
            .map_err(|_| BackupError::new("Could not deliver helper input"))?;
        if status != StatusCode::OK {
            return Err(BackupError::new(format!(
                "Docker rejected helper input delivery (HTTP {})",
                status.as_u16()
            )));
        }
        Ok(())
    }

    /// The normal server is stopped. Single-user mode touches only the restored
    /// volume, listens on no sockets, and does not change pg_hba.conf. Do not
    /// collect logs: a PostgreSQL error can include the failing SQL statement.
    async fn reconcile_postgres_password(&self, top: &StackTopology, sql: &str) -> BResult<()> {
        let body = json!({
            "Image": top.postgres_image,
            "Entrypoint": ["/bin/sh", "-ceu"],
            "Cmd": [concat!(
                "exec </tmp/helper-in/restore.sql; rm -f /tmp/helper-in/restore.sql; ",
                "exec gosu postgres postgres --single -D \"$PGDATA\" ",
                "-c exit_on_error=on -c logging_collector=off -c log_destination=stderr ",
                "-c password_encryption=scram-sha-256 -c search_path=pg_catalog template1"
            )],
            "Labels": {
                (PROJECT_LABEL): top.project,
                (ONEOFF_LABEL): "True",
                (HELPER_LABEL): "true",
            },
            "HostConfig": {
                "Mounts": [{
                    "Type": "volume",
                    "Source": top.core_volumes["postgres-data"],
                    "Target": "/var/lib/postgresql/data",
                }],
                "NetworkMode": "none",
                "SecurityOpt": ["no-new-privileges:true"],
                "LogConfig": {"Type": "none"},
            },
        });
        let id = self.create_helper(body).await.map_err(|_| {
            BackupError::new("Could not create the PostgreSQL credential reconciliation helper")
        })?;
        let result = async {
            self.upload_helper_input(&id, &[("restore.sql", sql.as_bytes())])
                .await?;
            self.start_container(&id).await?;
            let (status, response) = self
                .docker_json(
                    Method::POST,
                    &format!("{API}/containers/{id}/wait?condition=not-running"),
                    Value::Null,
                    Duration::from_secs(120),
                )
                .await
                .map_err(|_| BackupError::new("PostgreSQL credential reconciliation timed out"))?;
            if status != StatusCode::OK || response["StatusCode"].as_i64() != Some(0) {
                return Err(BackupError::new(
                    "Could not reconcile restored PostgreSQL credentials. Check that the destination login role exists in the backup.",
                ));
            }
            Ok(())
        }
        .await;
        self.force_remove(&id)
            .await
            .map_err(|_| BackupError::new("Could not remove the PostgreSQL restore helper"))?;
        result
    }

    async fn run_pg_controldata(
        &self,
        project: &str,
        pg_image: &str,
        staging_volume: Option<&str>,
        args: &[&str],
        need_dac_read_search: bool,
    ) -> BResult<String> {
        let mut mounts = Vec::new();
        if let Some(vol) = staging_volume {
            mounts.push(json!({
                "Type": "volume",
                "Source": vol,
                "Target": "/staging",
                "ReadOnly": true,
            }));
        }
        let cap_add: Vec<&str> = if need_dac_read_search {
            vec!["DAC_READ_SEARCH"]
        } else {
            vec![]
        };
        let body = json!({
            "Image": pg_image,
            "Entrypoint": ["pg_controldata"],
            "Cmd": args,
            "Env": ["LC_ALL=C"],
            "Labels": {
                (PROJECT_LABEL): project,
                (ONEOFF_LABEL): "True",
                (HELPER_LABEL): "true",
            },
            "HostConfig": {
                "Mounts": mounts,
                "NetworkMode": "none",
                "ReadonlyRootfs": true,
                "CapDrop": ["ALL"],
                "CapAdd": cap_add,
                "SecurityOpt": ["no-new-privileges:true"],
            },
        });
        let id = self.create_helper(body).await.map_err(|_| {
            BackupError::new("Could not create pg_controldata verification container")
        })?;
        let res = async {
            self.start_container(&id).await?;
            let (status, wait_res) = self
                .docker_json(
                    Method::POST,
                    &format!("{API}/containers/{id}/wait?condition=not-running"),
                    Value::Null,
                    Duration::from_secs(120),
                )
                .await
                .map_err(|_| BackupError::new("pg_controldata verification timed out"))?;
            if status != StatusCode::OK || wait_res["StatusCode"].as_i64() != Some(0) {
                return Err(BackupError::new("pg_controldata verification failed"));
            }
            let logs = self
                .docker_get(
                    &format!("{API}/containers/{id}/logs?stdout=true&stderr=false"),
                    256 * 1024,
                )
                .await
                .map_err(|_| BackupError::new("Could not read pg_controldata output"))?;
            runtime::raw_docker_payload(&logs, 1)
                .map_err(|_| BackupError::new("Invalid pg_controldata log stream"))
        }
        .await;
        self.force_remove(&id)
            .await
            .map_err(|_| BackupError::new("Could not remove the PostgreSQL verification helper"))?;
        res
    }

    async fn check_postgres_shutdown(
        &self,
        project: &str,
        staging_volume: &str,
        pg_subpath: &str,
        pg_image: &str,
    ) -> BResult<()> {
        let target = format!("/staging/{pg_subpath}");
        let output = self
            .run_pg_controldata(project, pg_image, Some(staging_volume), &[&target], true)
            .await?;
        let state = output
            .lines()
            .filter_map(|line| line.split_once(':'))
            .find(|(k, _)| k.trim() == "Database cluster state")
            .map(|(_, v)| v.trim());
        if state != Some("shut down") {
            return Err(BackupError::new(
                "PostgreSQL control file does not report a clean primary shutdown",
            ));
        }
        Ok(())
    }

    // --------------------------------------------------- stack stop/start

    async fn stop_stack_services(
        &self,
        top: &StackTopology,
        order: &[&str],
        operation: &str,
        job_id: &str,
    ) -> BResult<Vec<RecordedService>> {
        let mut recorded = Vec::new();
        for &svc in order {
            for (cid, row) in &top.members {
                if service_of(row) != svc {
                    continue;
                }
                let stop_timeout = row["Config"]["StopTimeout"].as_u64().unwrap_or(0);
                recorded.push(RecordedService {
                    id: cid.clone(),
                    service: svc.to_owned(),
                    restart: restart_policy_string(row),
                    grace: stop_timeout.max(90),
                });
            }
        }
        let journal = Journal {
            project: top.project.clone(),
            phase: "stopping".to_owned(),
            services: recorded.clone(),
            updated_at: now_secs(),
            operation: Some(operation.to_owned()),
            safety_snapshot: None,
        };
        self.write_journal(&journal)?;

        let total_svcs = recorded.len() as u64;
        let stop_res: BResult<()> = async {
            for item in &recorded {
                self.update_restart_policy(&item.id, NO_RESTART).await?;
            }
            for (idx, item) in recorded.iter().enumerate() {
                self.set_progress(
                    operation,
                    Some(job_id),
                    "stopping",
                    format!("Stopping {} ({}/{total_svcs})…", item.service, idx + 1),
                    Some((idx + 1) as u64),
                    Some(total_svcs),
                    None,
                    None,
                    None,
                );
                let row = self.inspect_container_req(&item.id).await?;
                if is_running(&row) {
                    let grace = if item.service == "backend" {
                        // First SIGTERM starts drain; second SIGTERM after 1.5s trips
                        // DrainingServer._expedite so restore does not wait 3600s or hit SIGKILL.
                        self.signal_container(&item.id, "SIGTERM").await?;
                        sleep(Duration::from_millis(1500)).await;
                        60
                    } else {
                        item.grace
                    };
                    self.stop_container(&item.id, grace).await?;
                }
                let after = self.inspect_container_req(&item.id).await?;
                if after["State"]["Running"] == true {
                    return Err(BackupError::new(format!(
                        "Service {} did not stop cleanly",
                        item.service
                    )));
                }
                if after["State"]["ExitCode"].as_i64() == Some(137) {
                    return Err(BackupError::new(format!(
                        "Service {} was force-killed (SIGKILL)",
                        item.service
                    )));
                }
            }
            Ok(())
        }
        .await;

        if let Err(err) = stop_res {
            // Never leave services partially stopped or with restart=no when stopping aborts!
            let restart_order = if order.contains(&"backend") {
                START_AFTER_RESTORE
            } else {
                START_AFTER_CAPTURE
            };
            let _ = self
                .start_recorded_services(&recorded, restart_order, true, &top.project)
                .await;
            return Err(err);
        }
        Ok(recorded)
    }

    fn write_journal(&self, journal: &Journal) -> BResult<()> {
        atomic_write_json(
            &self.backup_cfg()?.control_dir.join(JOURNAL_FILE),
            &json!(journal),
            0o600,
            false,
        )
    }

    fn mark_restore_journal(&self, phase: &str, safety: Option<&str>) -> BResult<()> {
        let mut journal = read_journal(&self.backup_cfg()?.control_dir.join(JOURNAL_FILE))?
            .ok_or_else(|| BackupError::new("Missing restore recovery journal"))?;
        journal.phase = phase.to_owned();
        journal.safety_snapshot = safety.map(str::to_owned);
        journal.updated_at = now_secs();
        self.write_journal(&journal)
    }

    async fn start_recorded_services(
        &self,
        recorded: &[RecordedService],
        order: &[&str],
        wait_healthy: bool,
        project: &str,
    ) -> BResult<()> {
        let cfg = self.backup_cfg()?;
        let mut by_svc: HashMap<&str, Vec<&RecordedService>> = HashMap::new();
        for item in recorded {
            if !order.contains(&item.service.as_str()) {
                return Err(BackupError::new("Unexpected service in backup journal"));
            }
            by_svc.entry(item.service.as_str()).or_default().push(item);
        }
        let total_svcs = recorded.len() as u64;
        let mut started_count = 0u64;
        let mut errors = Vec::new();
        for &svc in order {
            for item in by_svc.get(svc).into_iter().flatten() {
                started_count += 1;
                if total_svcs > 0 {
                    let prev = self.read_progress();
                    let op = prev
                        .as_ref()
                        .map(|p| p.operation.as_str())
                        .unwrap_or("capture");
                    let jid = prev.as_ref().and_then(|p| p.job_id.as_deref());
                    self.set_progress(
                        op,
                        jid,
                        "restarting",
                        format!("Starting {svc} ({started_count}/{total_svcs})…"),
                        Some(started_count),
                        Some(total_svcs),
                        None,
                        None,
                        None,
                    );
                }
                let start_res: BResult<()> = async {
                    if !valid_docker_id(&item.id) {
                        return Err(BackupError::new("Invalid recorded service identity"));
                    }
                    let current = self.inspect_container_req(&item.id).await?;
                    if project_of(&current) != project || service_of(&current) != item.service {
                        return Err(BackupError::new(
                            "Recorded service no longer belongs to this stack",
                        ));
                    }
                    self.update_restart_policy(&item.id, &item.restart).await?;
                    if !is_running(&current) {
                        self.start_container(&item.id).await?;
                    }
                    let wait_for_worker = svc == "worker" && order.contains(&"backend");
                    if wait_healthy
                        && (wait_for_worker
                            || matches!(svc, "postgres" | "temporal" | "maxio" | "backend"))
                    {
                        let deadline = Instant::now() + Duration::from_secs(180);
                        loop {
                            let state = self.inspect_container_req(&item.id).await?;
                            if is_healthy(&state)
                                && (!wait_for_worker
                                    || state["State"]["Health"]["Status"] == "healthy")
                            {
                                break;
                            }
                            if !is_running(&state) {
                                return Err(BackupError::new(format!(
                                    "Service {svc} exited during startup"
                                )));
                            }
                            if Instant::now() >= deadline {
                                return Err(BackupError::new(format!(
                                    "Service {svc} did not become healthy in time"
                                )));
                            }
                            sleep(Duration::from_millis(1500)).await;
                        }
                    }
                    Ok(())
                }
                .await;

                if let Err(err) = start_res {
                    errors.push(format!("{svc}: {}", err.0));
                }
            }
        }
        if !errors.is_empty() {
            return Err(BackupError::new(format!(
                "Could not restart all services: {}",
                errors.join("; ")
            )));
        }
        remove_control(&cfg.control_dir.join(JOURNAL_FILE))
    }

    // --------------------------------------------------- restore status store

    fn read_restore_status(&self) -> Value {
        let Ok(cfg) = self.backup_cfg() else {
            return json!({"status": "idle"});
        };
        let _guard = self.backup.status_io.lock().unwrap();
        read_json_file(&cfg.control_dir.join(RESTORE_STATUS_FILE))
            .unwrap_or_else(|| json!({"status": "idle"}))
    }

    fn update_restore_status(&self, patch: Value) -> BResult<()> {
        let cfg = self.backup_cfg()?;
        let _guard = self.backup.status_io.lock().unwrap();
        let path = cfg.control_dir.join(RESTORE_STATUS_FILE);
        let mut current = read_json_file(&path).unwrap_or_else(|| json!({}));
        if let (Some(dst), Some(src)) = (current.as_object_mut(), patch.as_object()) {
            for (k, v) in src {
                dst.insert(k.clone(), v.clone());
            }
            dst.insert("updated_at".to_owned(), json!(now_secs()));
        }
        atomic_write_json(&path, &current, 0o600, false)
    }

    // --------------------------------------------------- backup operations

    async fn op_inventory(self: &Arc<Self>) -> BResult<Value> {
        let cfg = self.backup_cfg()?;
        let _lock = self.backup.op_lock.lock().await;
        self.require_no_deployment()?;
        if present(&cfg.control_dir.join(JOURNAL_FILE)) {
            return Err(BackupError::new(
                "An interrupted backup or restore requires recovery",
            ));
        }
        let (top, rows) = self.discover_topology().await?;
        self.assert_no_foreign_writers(&top, &rows)?;
        if !top.members.values().all(is_running) {
            return Err(BackupError::new(
                "All stack services must be running before backup",
            ));
        }
        let mut vol_map = top.core_volumes.clone();
        for name in top.dynamic_volumes.keys() {
            vol_map.insert(name.clone(), name.clone());
        }
        let result = self
            .run_backup_helper(
                &top.project,
                &top.staging_volume,
                None,
                &vol_map,
                true,
                vec![
                    "inventory".into(),
                    "--volumes".into(),
                    "/volumes".into(),
                    "--staging".into(),
                    "/staging".into(),
                ],
                &[],
                600,
                None,
            )
            .await?;
        Ok(json!({
            "ok": true,
            "datasets": result["datasets"],
            "available_bytes": result["available_bytes"],
            "guard_space_supported": true,
            "staging_device": result["staging_device"],
            "release": top.release,
            "environment": top.environment,
            "project": top.project,
        }))
    }

    async fn op_capture(self: &Arc<Self>, job_id: &str, guard_space: bool) -> BResult<Value> {
        if !BACKUP_ID_RE.is_match(job_id) {
            return Err(BackupError::new("Invalid backup job ID"));
        }
        let cfg = self.backup_cfg()?;
        let _lock = self.backup.op_lock.lock().await;
        if present(&cfg.control_dir.join(JOURNAL_FILE)) {
            return Err(BackupError::new(
                "An interrupted backup or restore requires recovery",
            ));
        }
        self.require_no_deployment()?;
        self.verify_backend_admission(job_id, true)?;

        // Fence new broker work and wait for any active agent turns to finish.
        let _fence = MaintenanceGuard::acquire(self);
        self.set_progress(
            "capture",
            Some(job_id),
            "draining",
            "Waiting for active agent turns to finish…",
            None,
            None,
            None,
            None,
            None,
        );
        self.wait_for_active_turns(120).await?;

        let (top, rows) = self.discover_topology().await?;
        self.assert_no_foreign_writers(&top, &rows)?;

        let recorded = self
            .stop_stack_services(&top, STOP_FOR_CAPTURE, "capture", job_id)
            .await?;
        let snap_rel = format!("snapshots/{job_id}");
        let capture_result: BResult<Value> = async {
            self.verify_backend_admission(job_id, true)?;
            let meta = json!({
                "id": job_id,
                "app": top.project,
                "environment": top.environment,
                "release": top.release,
                "created_at": now_rfc3339(),
                "core": top.core_volumes,
                "dynamic": top.dynamic_volumes,
                "postgres_image": top.postgres_image,
            });
            let meta_bytes = serde_json::to_vec(&meta)
                .map_err(|_| BackupError::new("Could not encode snapshot metadata"))?;
            let mut vol_map = top.core_volumes.clone();
            for name in top.dynamic_volumes.keys() {
                vol_map.insert(name.clone(), name.clone());
            }
            let total_vols = vol_map.len() as u64;
            self.set_progress(
                "capture",
                Some(job_id),
                "copying",
                format!("Preparing snapshot of {total_vols} volumes…"),
                Some(0),
                Some(total_vols),
                None,
                None,
                None,
            );
            let res = self
                .run_backup_helper(
                    &top.project,
                    &top.staging_volume,
                    None,
                    &vol_map,
                    true,
                    {
                        let mut args = vec![
                            "capture".into(),
                            "--volumes".into(),
                            "/volumes".into(),
                            "--target".into(),
                            format!("/staging/{snap_rel}"),
                            "--meta".into(),
                            "/tmp/helper-in/meta.json".into(),
                        ];
                        if guard_space {
                            args.push("--guard-space".into());
                        }
                        args
                    },
                    &[("meta.json", &meta_bytes)],
                    7200,
                    Some(("capture", Some(job_id), false)),
                )
                .await?;
            self.set_progress(
                "capture",
                Some(job_id),
                "verifying_pg",
                "Verifying clean PostgreSQL shutdown…",
                Some(total_vols),
                Some(total_vols),
                Some("postgres-data".into()),
                None,
                None,
            );
            self.check_postgres_shutdown(
                &top.project,
                &top.staging_volume,
                &format!("{snap_rel}/datasets/postgres-data"),
                &top.postgres_image,
            )
            .await?;
            self.verify_backend_admission(job_id, true)?;
            Ok(json!({"ok": true, "manifest": res["manifest"]}))
        }
        .await;

        if capture_result.is_err() {
            if self.remove_backup_helpers(&top.project).await.is_ok() {
                let _ = self
                    .start_recorded_services(&recorded, START_AFTER_CAPTURE, true, &top.project)
                    .await;
            }
            self.clear_progress();
        }
        // The journal also keeps the maintenance fence held until release.
        capture_result
    }

    async fn op_release(&self) -> BResult<Value> {
        let cfg = self.backup_cfg()?;
        let _lock = self.backup.op_lock.lock().await;
        let journal_path = cfg.control_dir.join(JOURNAL_FILE);
        if let Some(journal) = read_journal(&journal_path)? {
            if !journal.safe_to_restart() || journal.operation.as_deref() == Some("restore") {
                return Err(BackupError::new(
                    "The restore journal requires operator recovery",
                ));
            }
            let project = self.backup_project().await?;
            if journal.project != project {
                return Err(BackupError::new(
                    "Backup journal belongs to another project",
                ));
            }
            self.remove_backup_helpers(&project).await?;
            self.start_recorded_services(&journal.services, START_AFTER_CAPTURE, true, &project)
                .await?;
        }
        self.clear_progress();
        Ok(json!({"ok": true}))
    }

    async fn op_package(
        self: &Arc<Self>,
        job_id: &str,
        recipient: &str,
        guard_space: bool,
    ) -> BResult<Value> {
        if !BACKUP_ID_RE.is_match(job_id) {
            return Err(BackupError::new("Invalid backup job ID"));
        }
        if !AGE_RECIPIENT_RE.is_match(recipient) {
            return Err(BackupError::new("A native age recipient is required"));
        }
        let _lock = self.backup.op_lock.lock().await;
        self.require_no_deployment()?;
        if present(&self.backup_cfg()?.control_dir.join(JOURNAL_FILE)) {
            return Err(BackupError::new(
                "An interrupted backup or restore requires recovery",
            ));
        }
        let (top, _) = self.discover_topology().await?;
        self.set_progress(
            "package",
            Some(job_id),
            "encrypting",
            "Compressing & encrypting archive…",
            None,
            None,
            None,
            Some(0),
            None,
        );
        let res = self
            .run_backup_helper(
                &top.project,
                &top.staging_volume,
                Some((&top.archives_volume, false)),
                &BTreeMap::new(),
                true,
                {
                    let mut args = vec![
                        "package".into(),
                        "--staging".into(),
                        "/staging".into(),
                        "--archives".into(),
                        "/archives".into(),
                        "--job-id".into(),
                        job_id.to_owned(),
                        "--recipient".into(),
                        recipient.to_owned(),
                    ];
                    if guard_space {
                        args.push("--guard-space".into());
                    }
                    args
                },
                &[],
                7200,
                Some(("package", Some(job_id), false)),
            )
            .await;
        self.clear_progress();
        let res = res?;
        Ok(json!({
            "ok": true,
            "published_direct": true,
            "size": res["size"],
            "sha256": res["sha256"],
            "release": res["release"],
            "created_at": res["created_at"],
            "dataset_bytes": res["dataset_bytes"],
            "dataset_count": res["dataset_count"],
        }))
    }

    async fn op_discard(self: &Arc<Self>, job_id: Option<&str>) -> BResult<Value> {
        let _lock = self.backup.op_lock.lock().await;
        self.require_no_deployment()?;
        if present(&self.backup_cfg()?.control_dir.join(JOURNAL_FILE)) {
            return Err(BackupError::new(
                "An interrupted backup or restore requires recovery",
            ));
        }
        let (top, _) = self.discover_topology().await?;
        let mut args = vec!["discard".into(), "--staging".into(), "/staging".into()];
        if let Some(id) = job_id
            && BACKUP_ID_RE.is_match(id)
        {
            args.push("--job-id".into());
            args.push(id.to_owned());
        }
        self.run_backup_helper(
            &top.project,
            &top.staging_volume,
            None,
            &BTreeMap::new(),
            true,
            args,
            &[],
            300,
            None,
        )
        .await?;
        self.clear_progress();
        Ok(json!({"ok": true}))
    }

    // --------------------------------------------------- restore verify & apply

    async fn preflight_restore(
        &self,
        top: &StackTopology,
        manifest: &Value,
        snapshot_rel: &str,
        staging_free_bytes: u64,
        require_safety_headroom: bool,
    ) -> BResult<Value> {
        let pg_major = manifest["postgres"]["major"]
            .as_str()
            .ok_or_else(|| BackupError::new("Manifest is missing PostgreSQL major version"))?;
        let pg_out = self
            .run_pg_controldata(
                &top.project,
                &top.postgres_image,
                None,
                &["--version"],
                false,
            )
            .await?;
        if let Some(caps) = PG_MAJOR_RE.captures(&pg_out)
            && &caps[1] != pg_major
        {
            return Err(BackupError::new(format!(
                "PostgreSQL major version mismatch (backup is PG {pg_major}, instance is PG {})",
                &caps[1]
            )));
        }
        self.check_postgres_shutdown(
            &top.project,
            &top.staging_volume,
            &format!("{snapshot_rel}/datasets/postgres-data"),
            &top.postgres_image,
        )
        .await?;

        let needed = manifest["bytes"].as_u64().unwrap_or(0) + 256 * 1024 * 1024;
        let safety_fits = staging_free_bytes >= needed;
        if require_safety_headroom && !safety_fits {
            return Err(BackupError::new(format!(
                "Not enough free space on the backup staging volume for a pre-restore safety snapshot \
                 (need {} MiB, have {} MiB). Free disk space or choose to skip the safety snapshot.",
                needed / (1024 * 1024),
                staging_free_bytes / (1024 * 1024)
            )));
        }
        Ok(json!({
            "safety_snapshot_fits": safety_fits,
            "staging_free_bytes": staging_free_bytes,
            "safety_needed_bytes": needed,
        }))
    }

    async fn prepare_verified_snapshot(
        self: &Arc<Self>,
        archive_mount_path: &str,
        secret_key: &str,
        token: &str,
        source_upload: Option<String>,
        mirror_restore_status: bool,
    ) -> BResult<PreparedRestore> {
        let cfg = self.backup_cfg()?;
        let (top, rows) = self.discover_topology().await?;
        self.assert_no_foreign_writers(&top, &rows)?;
        let key_payload = format!("{secret_key}\n");
        let helper_res = self
            .run_backup_helper(
                &top.project,
                &top.staging_volume,
                Some((&top.archives_volume, true)),
                &BTreeMap::new(),
                true,
                vec![
                    "verify-restore".into(),
                    "--staging".into(),
                    "/staging".into(),
                    "--archive".into(),
                    archive_mount_path.to_owned(),
                    "--token".into(),
                    token.to_owned(),
                    "--key-file".into(),
                    "/tmp/helper-in/age.key".into(),
                ],
                &[("age.key", key_payload.as_bytes())],
                7200,
                Some(("verify_restore", Some(token), mirror_restore_status)),
            )
            .await?;

        let manifest = helper_res["manifest"].clone();
        let snapshot_rel = helper_res["snapshot_rel"]
            .as_str()
            .ok_or_else(|| BackupError::new("Helper did not return staged snapshot path"))?
            .to_owned();
        let free_bytes = helper_res["staging_free_bytes"].as_u64().unwrap_or(0);
        let space_info = self
            .preflight_restore(&top, &manifest, &snapshot_rel, free_bytes, false)
            .await?;

        let datasets: Vec<String> = manifest["datasets"]
            .as_object()
            .map(|m| {
                let mut keys: Vec<_> = m.keys().cloned().collect();
                keys.sort();
                keys
            })
            .unwrap_or_default();
        let preview = json!({
            "id": manifest["id"],
            "created_at": manifest["created_at"],
            "release": manifest["release"],
            "environment": manifest["environment"],
            "bytes": manifest["bytes"],
            "datasets": datasets,
            "postgres_major": manifest["postgres"]["major"],
            "same_environment": manifest["environment"].as_str() == Some(top.environment.as_str()),
            "same_release": manifest["release"].as_str() == Some(top.release.as_str()),
            "verify_token": token,
            "safety_snapshot_fits": space_info["safety_snapshot_fits"],
            "staging_free_bytes": space_info["staging_free_bytes"],
            "safety_needed_bytes": space_info["safety_needed_bytes"],
        });
        let prepared = PreparedRestore {
            token: token.to_owned(),
            snapshot_rel,
            manifest,
            preview,
            source_upload,
            created_at: now_secs(),
        };
        atomic_write_json(
            &cfg.control_dir.join(PREPARED_META_FILE),
            &serde_json::to_value(&prepared).unwrap_or(Value::Null),
            0o600,
            false,
        )?;
        Ok(prepared)
    }

    async fn op_verify_restore(
        self: &Arc<Self>,
        archive_id: Option<&str>,
        upload_name: Option<&str>,
        secret_key_raw: &str,
        async_mode: bool,
    ) -> BResult<Value> {
        let jobs = self.admit_restore()?;
        let lock = self
            .backup
            .op_lock
            .try_lock()
            .map_err(|_| BackupError::new("Another backup operation is active"))?;
        let key = extract_secret_key(secret_key_raw)?;
        let (archive_mount_path, source_upload) =
            resolve_archive_mount_path(archive_id, upload_name)?;
        let token = short_token(&archive_mount_path);

        if !async_mode {
            let prepared = self
                .prepare_verified_snapshot(&archive_mount_path, &key, &token, source_upload, false)
                .await;
            self.clear_progress();
            let prepared = prepared?;
            return Ok(json!({"ok": true, "restore_preview": prepared.preview}));
        }

        drop(lock);
        self.update_restore_status(json!({
            "id": token,
            "backup_id": Value::Null,
            "release": Value::Null,
            "status": "verifying",
            "stage": "decrypting",
            "message": "Decrypting and verifying archive checksums…",
            "started_at": now_secs(),
            "finished_at": Value::Null,
            "error": "",
            "preview": Value::Null,
        }))?;

        let broker = self.clone();
        let token_clone = token.clone();
        tokio::spawn(async move {
            let _jobs = jobs;
            let _lock = broker.backup.op_lock.lock().await;
            let res = broker
                .prepare_verified_snapshot(
                    &archive_mount_path,
                    &key,
                    &token_clone,
                    source_upload,
                    true,
                )
                .await;
            broker.clear_progress();
            let _ = match res {
                Ok(prepared) => broker.update_restore_status(json!({
                    "id": token_clone,
                    "backup_id": prepared.preview["id"],
                    "release": prepared.preview["release"],
                    "status": "verified",
                    "stage": "verified",
                    "message": "Archive verified — ready to restore.",
                    "finished_at": now_secs(),
                    "error": "",
                    "preview": prepared.preview,
                })),
                Err(err) => broker.update_restore_status(json!({
                    "id": token_clone,
                    "status": "verify_failed",
                    "stage": "verify_failed",
                    "message": err.0,
                    "error": err.0,
                    "finished_at": now_secs(),
                    "preview": Value::Null,
                })),
            };
        });

        Ok(json!({"ok": true, "restore": self.read_restore_status()}))
    }

    async fn ensure_dynamic_volumes(
        &self,
        top: &StackTopology,
        manifest: &Value,
    ) -> BResult<BTreeMap<String, String>> {
        let existing: BTreeSet<String> = self
            .list_volumes_all()
            .await?
            .into_iter()
            .filter_map(|v| v["Name"].as_str().map(str::to_owned))
            .collect();
        let mut target_map = top.core_volumes.clone();
        if let Some(dynamic) = manifest["dynamic"].as_object() {
            for (vname, labels) in dynamic {
                if !existing.contains(vname) {
                    self.create_volume(vname, labels).await.map_err(|_| {
                        BackupError::new(format!("Could not create dynamic volume {vname}"))
                    })?;
                }
                target_map.insert(vname.clone(), vname.clone());
            }
        }
        Ok(target_map)
    }

    #[allow(clippy::too_many_arguments)]
    async fn op_start_restore(
        self: &Arc<Self>,
        verify_token: Option<&str>,
        archive_id: Option<&str>,
        upload_name: Option<&str>,
        secret_key_raw: Option<&str>,
        pause_schedules: bool,
        skip_safety_snapshot: bool,
    ) -> BResult<Value> {
        let cfg = self.backup_cfg()?;
        let jobs = self.admit_restore()?;
        let prepared = {
            let _lock = self
                .backup
                .op_lock
                .try_lock()
                .map_err(|_| BackupError::new("Another backup operation is active"))?;
            if let Some(token) = verify_token.filter(|t| !t.is_empty()) {
                if !BACKUP_ID_RE.is_match(token) {
                    return Err(BackupError::new("Invalid verification token"));
                }
                let raw =
                    read_json_file(&cfg.control_dir.join(PREPARED_META_FILE)).ok_or_else(|| {
                        BackupError::new(
                            "Verified restore session expired. Please verify the backup again.",
                        )
                    })?;
                let prep: PreparedRestore = serde_json::from_value(raw).map_err(|_| {
                    BackupError::new(
                        "Verified restore session expired. Please verify the backup again.",
                    )
                })?;
                if prep.token != token {
                    return Err(BackupError::new(
                        "Verified restore session expired. Please verify the backup again.",
                    ));
                }
                let (top, rows) = self.discover_topology().await?;
                self.assert_no_foreign_writers(&top, &rows)?;
                let check = self
                    .run_backup_helper(
                        &top.project,
                        &top.staging_volume,
                        None,
                        &BTreeMap::new(),
                        true,
                        vec![
                            "staging-check".into(),
                            "--staging".into(),
                            "/staging".into(),
                            "--snapshot-rel".into(),
                            prep.snapshot_rel.clone(),
                        ],
                        &[],
                        60,
                        None,
                    )
                    .await?;
                if check["exists"] != true {
                    return Err(BackupError::new(
                        "Verified snapshot data is no longer staged. Please verify again.",
                    ));
                }
                let free = check["staging_free_bytes"].as_u64().unwrap_or(0);
                self.preflight_restore(
                    &top,
                    &prep.manifest,
                    &prep.snapshot_rel,
                    free,
                    !skip_safety_snapshot,
                )
                .await?;
                prep
            } else {
                let raw_key = secret_key_raw
                    .filter(|s| !s.trim().is_empty())
                    .ok_or_else(|| {
                        BackupError::new("Enter your recovery key to restore this backup.")
                    })?;
                let key = extract_secret_key(raw_key)?;
                let (archive_mount_path, source_upload) =
                    resolve_archive_mount_path(archive_id, upload_name)?;
                let token = short_token(&archive_mount_path);
                let prep = self
                    .prepare_verified_snapshot(
                        &archive_mount_path,
                        &key,
                        &token,
                        source_upload,
                        false,
                    )
                    .await?;
                if !skip_safety_snapshot && prep.preview["safety_snapshot_fits"] != true {
                    let needed = prep.preview["safety_needed_bytes"].as_u64().unwrap_or(0);
                    let free = prep.preview["staging_free_bytes"].as_u64().unwrap_or(0);
                    return Err(BackupError::new(format!(
                        "Not enough free space on the backup staging volume for a pre-restore safety snapshot \
                         (need {} MiB, have {} MiB). Free disk space or choose to skip the safety snapshot.",
                        needed / (1024 * 1024),
                        free / (1024 * 1024)
                    )));
                }
                prep
            }
        };

        let restore_id = short_token(prepared.manifest["id"].as_str().unwrap_or("restore"));
        let backup_id = prepared.manifest["id"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let release = prepared.manifest["release"]
            .as_str()
            .unwrap_or_default()
            .to_owned();
        let bytes = prepared.manifest["bytes"].as_u64().unwrap_or(0);

        self.update_restore_status(json!({
            "id": restore_id,
            "backup_id": backup_id,
            "release": release,
            "status": "applying",
            "stage": "stopping",
            "message": "Stopping services and preparing restore…",
            "started_at": now_secs(),
            "finished_at": Value::Null,
            "error": "",
            "pause_schedules": pause_schedules,
            "preview": null,
        }))?;

        let broker = self.clone();
        let rid = restore_id.clone();
        tokio::spawn(async move {
            let _jobs = jobs;
            broker
                .run_restore_worker(rid, prepared, pause_schedules, skip_safety_snapshot)
                .await;
        });

        Ok(json!({
            "ok": true,
            "restore": {
                "id": restore_id,
                "backup_id": backup_id,
                "release": release,
                "bytes": bytes,
                "status": "applying",
            }
        }))
    }

    async fn run_restore_worker(
        self: Arc<Self>,
        restore_id: String,
        prepared: PreparedRestore,
        pause_schedules: bool,
        skip_safety_snapshot: bool,
    ) {
        // Give the backend HTTP 202 response time to flush to the user's browser before stopping backend.
        sleep(Duration::from_secs(1)).await;
        let safety_id = short_token(&format!("safety-{restore_id}"));
        let mut recorded: Vec<RecordedService> = Vec::new();
        let mut rolled_back = false;
        let mut data_at_risk = false;
        let mut last_top: Option<StackTopology> = None;

        let _lock = self.backup.op_lock.lock().await;
        let fence = MaintenanceGuard::acquire(&self);
        let work_res: BResult<()> = async {
            self.wait_for_active_turns(120).await?;

            let (top, rows) = self.discover_topology().await?;
            self.assert_no_foreign_writers(&top, &rows)?;
            let postgres_sql = destination_postgres_sql(&top)?;
            last_top = Some(top.clone());

            let _ = self.update_restore_status(json!({
                "stage": "stopping",
                "message": "Stopping services cleanly…",
            }));
            recorded = self
                .stop_stack_services(&top, STOP_FOR_RESTORE, "restore", &restore_id)
                .await?;

            let mut has_safety = false;
            if !skip_safety_snapshot {
                let _ = self.update_restore_status(json!({
                    "stage": "safety_snapshot",
                    "message": "Creating pre-restore safety snapshot…",
                }));
                let safety_meta = json!({
                    "id": safety_id,
                    "app": top.project,
                    "environment": top.environment,
                    "release": top.release,
                    "created_at": now_rfc3339(),
                    "core": top.core_volumes,
                    "dynamic": top.dynamic_volumes,
                    "postgres_image": top.postgres_image,
                });
                let meta_bytes = serde_json::to_vec(&safety_meta)
                    .map_err(|_| BackupError::new("Could not encode safety snapshot metadata"))?;
                let mut safety_vols = top.core_volumes.clone();
                for name in top.dynamic_volumes.keys() {
                    safety_vols.insert(name.clone(), name.clone());
                }
                self.run_backup_helper(
                    &top.project,
                    &top.staging_volume,
                    None,
                    &safety_vols,
                    true,
                    vec![
                        "capture".into(),
                        "--volumes".into(),
                        "/volumes".into(),
                        "--target".into(),
                        format!("/staging/snapshots/{safety_id}"),
                        "--meta".into(),
                        "/tmp/helper-in/meta.json".into(),
                    ],
                    &[("meta.json", &meta_bytes)],
                    7200,
                    Some(("restore", Some(&restore_id), true)),
                )
                .await?;
                has_safety = true;
            }

            let target_map = self
                .ensure_dynamic_volumes(&top, &prepared.manifest)
                .await?;
            let safety_snapshot = has_safety.then_some(safety_id.as_str());
            // Commit the point of no return before launching any writable helper.
            data_at_risk = true;
            self.mark_restore_journal("applying", safety_snapshot)?;
            atomic_write_bytes(
                &self.backup_cfg()?.control_dir.join("phase"),
                b"read-only",
                0o600,
                true,
            )?;
            let _ = self.update_restore_status(json!({
                "stage": "restoring",
                "message": "Restoring volumes and verifying checksums…",
            }));
            let apply_res = self
                .run_backup_helper(
                    &top.project,
                    &top.staging_volume,
                    None,
                    &target_map,
                    false,
                    vec![
                        "apply".into(),
                        "--volumes".into(),
                        "/volumes".into(),
                        "--snapshot".into(),
                        format!("/staging/{}", prepared.snapshot_rel),
                    ],
                    &[],
                    7200,
                    Some(("restore", Some(&restore_id), true)),
                )
                .await;

            let apply_res = async {
                apply_res?;
                let _ = self.update_restore_status(json!({
                    "stage": "restoring",
                    "message": "Applying destination PostgreSQL credentials…",
                }));
                self.reconcile_postgres_password(&top, &postgres_sql).await
            }
            .await;

            if let Err(apply_err) = apply_res {
                if has_safety {
                    self.remove_backup_helpers(&top.project).await?;
                    let _ = self.update_restore_status(json!({
                        "stage": "rolling_back",
                        "message": "Restore failed; rolling back to pre-restore safety snapshot…",
                    }));
                    let mut safety_vols = top.core_volumes.clone();
                    for name in top.dynamic_volumes.keys() {
                        safety_vols.insert(name.clone(), name.clone());
                    }
                    self.run_backup_helper(
                        &top.project,
                        &top.staging_volume,
                        None,
                        &safety_vols,
                        false,
                        vec![
                            "apply".into(),
                            "--volumes".into(),
                            "/volumes".into(),
                            "--snapshot".into(),
                            format!("/staging/snapshots/{safety_id}"),
                        ],
                        &[],
                        7200,
                        Some(("restore", Some(&restore_id), true)),
                    )
                    .await?;
                    self.mark_restore_journal("restart_safe", safety_snapshot)?;
                    data_at_risk = false;
                    rolled_back = true;
                    return Err(BackupError::new(format!(
                        "Restore failed and was safely rolled back to the previous state: {}",
                        apply_err.0
                    )));
                }
                return Err(BackupError::new(format!(
                    "Restore failed (safety snapshot was skipped): {}",
                    apply_err.0
                )));
            }

            // Write the optional schedule pause before allowing backend startup.
            let cfg = self.backup_cfg()?;
            let pause_marker = cfg.control_dir.join("post-restore-pause-schedules");
            if pause_schedules {
                atomic_write_bytes(&pause_marker, restore_id.as_bytes(), 0o600, true)?;
            } else {
                remove_control(&pause_marker)?;
            }
            self.mark_restore_journal("restart_safe", safety_snapshot)?;
            data_at_risk = false;
            atomic_write_bytes(&cfg.control_dir.join("phase"), b"open", 0o600, true)?;
            let _ = self.update_restore_status(json!({
                "stage": "restarting",
                "message": "Starting restored Denkzeug services…",
            }));
            self.start_recorded_services(&recorded, START_AFTER_RESTORE, true, &top.project)
                .await?;
            recorded.clear();

            Ok(())
        }
        .await;

        let work_res = match work_res {
            Err(err) if !data_at_risk && !recorded.is_empty() => {
                let top = last_top
                    .as_ref()
                    .expect("recorded services have a topology");
                let restart = async {
                    self.remove_backup_helpers(&top.project).await?;
                    atomic_write_bytes(
                        &self.backup_cfg()?.control_dir.join("phase"),
                        b"open",
                        0o600,
                        true,
                    )?;
                    self.start_recorded_services(&recorded, START_AFTER_RESTORE, true, &top.project)
                        .await
                }
                .await;
                match restart {
                    Ok(()) => Err(err),
                    Err(restart_err) => Err(BackupError::new(format!(
                        "{} Restart failed: {}",
                        err.0, restart_err.0
                    ))),
                }
            }
            result => result,
        };
        drop(fence);
        let recovery_required = data_at_risk
            || self
                .config
                .backup
                .as_ref()
                .is_some_and(|cfg| present(&cfg.control_dir.join(JOURNAL_FILE)));
        if recovery_required {
            if let Err(err) = work_res {
                eprintln!("Restore requires recovery: {}", err.0);
            }
            self.clear_progress();
            if let Some(top) = last_top {
                let _ = self.remove_backup_helpers(&top.project).await;
            }
            let _ = self.update_restore_status(json!({
                "status": "failed", "stage": "recovery_required", "message": RECOVERY_MESSAGE,
                "error": RECOVERY_MESSAGE, "finished_at": now_secs(),
            }));
            return; // Keep the journal, prepared archive, and any safety snapshot.
        }
        let _ = self.update_restore_status(match work_res {
            Ok(()) => json!({
                "status": "completed",
                "stage": "done",
                "message": "Instance restored and verified.",
                "finished_at": now_secs(),
                "error": "",
            }),
            Err(err) => json!({
                "status": "failed",
                "stage": if rolled_back { "rolled_back" } else { "failed" },
                "message": err.0,
                "error": err.0,
                "finished_at": now_secs(),
            }),
        });

        // Cleanup staged prepared restore + safety snapshot + optional temporary uploaded file.
        if let Ok(cfg) = self.backup_cfg() {
            let _ = fs::remove_file(cfg.control_dir.join(PREPARED_META_FILE));
        }
        self.clear_progress();
        if let Some(top) = last_top {
            let mut args = vec![
                "discard".into(),
                "--staging".into(),
                "/staging".into(),
                "--name".into(),
                format!("prepared-{}", prepared.token),
                "--name".into(),
                safety_id,
                "--no-prune".into(),
            ];
            let arch_mount = prepared.source_upload.as_deref().map(|upload| {
                args.push("--archives".into());
                args.push("/archives".into());
                args.push("--unlink-upload".into());
                args.push(upload.to_owned());
                (top.archives_volume.as_str(), false)
            });
            let _ = self
                .run_backup_helper(
                    &top.project,
                    &top.staging_volume,
                    arch_mount,
                    &BTreeMap::new(),
                    true,
                    args,
                    &[],
                    300,
                    None,
                )
                .await;
        }
    }
}

// --------------------------------------------------------------- HTTP handlers

fn respond(res: BResult<Value>) -> Response {
    match res {
        Ok(value) => Json(value).into_response(),
        Err(err) => (StatusCode::OK, Json(json!({"ok": false, "message": err.0}))).into_response(),
    }
}

pub(super) async fn status(State(broker): State<Arc<Broker>>) -> Response {
    if !broker.backup_configured() {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({"ok": false, "message": "Backup orchestration is not configured"})),
        )
            .into_response();
    }
    Json(json!({
        "ok": true,
        "status": "ok",
        "maintenance": broker.maintenance_active(),
        "restore": broker.read_restore_status(),
        "progress": broker.read_progress(),
    }))
    .into_response()
}

pub(super) async fn inventory(State(broker): State<Arc<Broker>>) -> Response {
    respond(broker.op_inventory().await)
}

#[derive(Deserialize)]
pub(super) struct JobBody {
    #[serde(default)]
    job_id: Option<String>,
    #[serde(default)]
    guard_space: bool,
}

pub(super) async fn capture(
    State(broker): State<Arc<Broker>>,
    Json(body): Json<JobBody>,
) -> Response {
    let Some(job_id) = body.job_id.as_deref() else {
        return respond(Err(BackupError::new("Missing backup job ID")));
    };
    respond(broker.op_capture(job_id, body.guard_space).await)
}

pub(super) async fn release(State(broker): State<Arc<Broker>>) -> Response {
    respond(broker.op_release().await)
}

#[derive(Deserialize)]
pub(super) struct PackageBody {
    #[serde(default)]
    job_id: Option<String>,
    #[serde(default)]
    recipient: Option<String>,
    #[serde(default)]
    guard_space: bool,
}

pub(super) async fn package(
    State(broker): State<Arc<Broker>>,
    Json(body): Json<PackageBody>,
) -> Response {
    let (Some(job_id), Some(recipient)) = (body.job_id.as_deref(), body.recipient.as_deref())
    else {
        return respond(Err(BackupError::new("Missing job ID or recipient")));
    };
    respond(broker.op_package(job_id, recipient, body.guard_space).await)
}

pub(super) async fn discard(
    State(broker): State<Arc<Broker>>,
    Json(body): Json<JobBody>,
) -> Response {
    respond(broker.op_discard(body.job_id.as_deref()).await)
}

#[derive(Deserialize)]
pub(super) struct VerifyRestoreBody {
    #[serde(default)]
    archive_id: Option<String>,
    #[serde(default)]
    upload_name: Option<String>,
    #[serde(default)]
    secret_key: Option<String>,
    #[serde(default, rename = "async")]
    async_mode: bool,
}

pub(super) async fn verify_restore(
    State(broker): State<Arc<Broker>>,
    Json(body): Json<VerifyRestoreBody>,
) -> Response {
    let Some(secret_key) = body.secret_key.as_deref().filter(|s| !s.trim().is_empty()) else {
        return respond(Err(BackupError::new(
            "Enter your recovery key to verify this backup.",
        )));
    };
    respond(
        broker
            .op_verify_restore(
                body.archive_id.as_deref(),
                body.upload_name.as_deref(),
                secret_key,
                body.async_mode,
            )
            .await,
    )
}

#[derive(Deserialize)]
pub(super) struct StartRestoreBody {
    #[serde(default)]
    verify_token: Option<String>,
    #[serde(default)]
    archive_id: Option<String>,
    #[serde(default)]
    upload_name: Option<String>,
    #[serde(default)]
    secret_key: Option<String>,
    #[serde(default = "default_true")]
    pause_schedules: bool,
    #[serde(default)]
    skip_safety_snapshot: bool,
}

fn default_true() -> bool {
    true
}

pub(super) async fn start_restore(
    State(broker): State<Arc<Broker>>,
    Json(body): Json<StartRestoreBody>,
) -> Response {
    respond(
        broker
            .op_start_restore(
                body.verify_token.as_deref(),
                body.archive_id.as_deref(),
                body.upload_name.as_deref(),
                body.secret_key.as_deref(),
                body.pause_schedules,
                body.skip_safety_snapshot,
            )
            .await,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extract_secret_key_accepts_full_keyfile_and_rejects_public_keys() {
        let secret = format!("AGE-SECRET-KEY-1{}", "Q".repeat(58));
        let keyfile = format!(
            "# created: 2026-04-15T00:00:00Z\n# public key: age1{}\n{secret}\n",
            "q".repeat(58)
        );
        assert_eq!(extract_secret_key(&keyfile).unwrap(), secret);
        assert_eq!(extract_secret_key(&secret).unwrap(), secret);
        assert!(extract_secret_key(&format!("age1{}", "q".repeat(58))).is_err());
        assert!(extract_secret_key("").is_err());
    }

    #[test]
    fn validates_package_and_artcraft_dynamic_volume_labels() {
        let ns = "denkzeug-workflows";
        let short = &hex::encode(Sha256::digest(ns.as_bytes()))[..12];
        let pkg_id = format!("pkgr_{}", "a".repeat(32));
        let mut pkg_labels = BTreeMap::new();
        pkg_labels.insert(DEPLOYMENT_LABEL.to_owned(), ns.to_owned());
        pkg_labels.insert("nautionette.package".to_owned(), pkg_id.clone());
        assert!(valid_dynamic_labels(
            &format!("nautionette-package-{short}-{pkg_id}"),
            &pkg_labels,
            ns
        ));
        assert!(!valid_dynamic_labels(
            &format!("nautionette-package-{short}-{pkg_id}"),
            &pkg_labels,
            "other-workflows"
        ));

        let sha = "b".repeat(64);
        let canonical = format!(
            r#"{{"app": "photocraft", "arch": "x86_64", "sha256": "{sha}", "version": "1.2.3"}}"#
        );
        let art_id = hex::encode(Sha256::digest(canonical.as_bytes()))[..32].to_owned();
        let mut art_labels = BTreeMap::new();
        art_labels.insert(DEPLOYMENT_LABEL.to_owned(), ns.to_owned());
        art_labels.insert("nautionette.artcraft".to_owned(), art_id.clone());
        art_labels.insert("nautionette.artcraft.app".to_owned(), "photocraft".into());
        art_labels.insert("nautionette.artcraft.version".to_owned(), "1.2.3".into());
        art_labels.insert("nautionette.artcraft.arch".to_owned(), "x86_64".into());
        art_labels.insert("nautionette.artcraft.sha256".to_owned(), sha);
        assert!(valid_dynamic_labels(
            &format!("nautionette-artcraft-{short}-{art_id}"),
            &art_labels,
            ns
        ));
    }

    #[test]
    fn resolve_archive_mount_path_rejects_traversal_and_invalid_names() {
        let id = "a".repeat(32);
        assert_eq!(
            resolve_archive_mount_path(Some(&id), None).unwrap(),
            (format!("/archives/denkzeug-{id}.tar.gz.age"), None)
        );
        assert!(resolve_archive_mount_path(Some("../etc/passwd"), None).is_err());
        assert!(resolve_archive_mount_path(None, Some(".restore-upload-abc.tar.gz.age")).is_ok());
        assert!(
            resolve_archive_mount_path(None, Some("../.restore-upload-abc.tar.gz.age")).is_err()
        );
        assert!(
            resolve_archive_mount_path(Some(&id), Some(".restore-upload-a.tar.gz.age")).is_err()
        );
        assert!(resolve_archive_mount_path(None, None).is_err());
    }
}
