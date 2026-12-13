//! Private host-controller protocol. Not reachable from the broker HTTP router.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::{
        ffi::OsStrExt,
        fs::{MetadataExt, OpenOptionsExt},
    },
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};

use axum::http::{Method, StatusCode};
use rustix::{
    fs::{FlockOperation, flock},
    process::geteuid,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{
    Broker, Config, new_state,
    packages::{short_hash, valid_revision},
    valid_docker_id,
};

#[cfg(test)]
#[path = "snapshot_tests.rs"]
mod tests;

const API: &str = "/v1.45";
const PROJECT: &str = "com.docker.compose.project";
const SERVICE: &str = "com.docker.compose.service";
const DEPLOY: &str = "nautionette.deployment";
const CORE: [(&str, &str, &str); 8] = [
    ("backend-data", "backend", "/data"),
    ("workflows", "backend", "/workflows"),
    ("artifacts", "backend", "/artifacts"),
    ("projects", "backend", "/projects"),
    ("chat-sessions", "backend", "/chat-sessions"),
    ("maxio-data", "maxio", "/data"),
    ("agentgateway-data", "agentgateway", "/data"),
    ("postgres-data", "postgres", "/var/lib/postgresql/data"),
];
const LIMIT: u64 = 8 * 1024 * 1024;
type Result<T> = io::Result<T>;
fn error(message: &'static str) -> io::Error {
    io::Error::other(message)
}

fn name(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 255
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct Volume {
    name: String,
    mountpoint: PathBuf,
    labels: BTreeMap<String, String>,
    created_at: String,
    device: u64,
    inode: u64,
}
impl Volume {
    fn read(row: &Value) -> Result<Self> {
        let invalid = || error("Expected a plain local Docker volume with a valid identity");
        let name = row["Name"]
            .as_str()
            .filter(|v| name(v))
            .ok_or_else(invalid)?;
        let path = PathBuf::from(row["Mountpoint"].as_str().ok_or_else(invalid)?);
        if row["Driver"] != "local"
            || row["Scope"] != "local"
            || !matches!(row.get("Options"), Some(Value::Null | Value::Object(_)))
            || row["Options"].as_object().is_some_and(|v| !v.is_empty())
            || !path.is_absolute()
            || path.file_name().is_none_or(|v| v != "_data")
            || path
                .parent()
                .and_then(Path::file_name)
                .is_none_or(|v| v != name)
            || fs::canonicalize(&path).ok().as_ref() != Some(&path)
            || !path.is_dir()
        {
            return Err(invalid());
        }
        let info = path.metadata().map_err(|_| invalid())?;
        Ok(Self {
            device: info.dev(),
            inode: info.ino(),
            name: name.to_owned(),
            mountpoint: path,
            labels: if row["Labels"].is_null() {
                BTreeMap::new()
            } else {
                serde_json::from_value(row["Labels"].clone()).map_err(|_| invalid())?
            },
            created_at: row["CreatedAt"]
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or_else(invalid)?
                .to_owned(),
        })
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct Actor {
    service: String,
    id: String,
    started_at: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct Inventory {
    project: String,
    namespace: String,
    core: BTreeMap<String, Volume>,
    dynamic: BTreeMap<String, Volume>,
    actors: Vec<Actor>,
}

#[derive(Debug, Serialize, Deserialize)]
struct Journal {
    version: u32,
    inventory: Inventory,
    targets: Vec<Actor>,
    armed: usize,
}

fn dynamic_kind(row: &Value, namespace: &str) -> Result<bool> {
    // Scan the whole daemon: a same-namespace name with missing/foreign labels must
    // fail instead of disappearing from a deployment-filtered list.
    let hash = short_hash(namespace.as_bytes(), 12);
    let kinds = [
        (
            format!("nautionette-package-{hash}-"),
            "nautionette.package",
        ),
        (
            format!("nautionette-artcraft-{hash}-"),
            "nautionette.artcraft",
        ),
    ];
    let volume = row["Name"]
        .as_str()
        .filter(|v| name(v))
        .ok_or(error("Invalid Docker volume inventory"))?;
    let labels = &row["Labels"];
    let owned = labels[DEPLOY] == namespace;
    let prefix = kinds.iter().find(|(p, _)| volume.starts_with(p));
    if !owned && prefix.is_none() {
        return Ok(false);
    }
    let Some((prefix, key)) = prefix else {
        return Err(error("Unknown deployment-labeled volume"));
    };
    let id = &volume[prefix.len()..];
    if !owned
        || !valid_revision(id)
        || labels[key] != id
        || kinds
            .iter()
            .any(|(_, other)| other != key && labels.get(other).is_some())
    {
        return Err(error("Dynamic volume ownership or revision does not match"));
    }
    Ok(true)
}

fn mounts(row: &Value) -> Result<&Vec<Value>> {
    row["Mounts"]
        .as_array()
        .ok_or(error("Cannot verify Docker mounts"))
}

fn named_mount<'a>(row: &'a Value, path: &str) -> Result<&'a str> {
    let mut found = mounts(row)?.iter().filter(|m| m["Destination"] == path);
    let mount = found
        .next()
        .ok_or(error("Required dataset is not mounted"))?;
    if mount["Type"] != "volume" || mount["RW"] != true || found.next().is_some() {
        return Err(error(
            "Required dataset is not a unique writable named volume",
        ));
    }
    mount["Name"]
        .as_str()
        .filter(|v| name(v))
        .ok_or(error("Invalid dataset volume name"))
}

fn labels(row: &Value) -> &Value {
    &row["Config"]["Labels"]
}
fn service(row: &Value) -> Option<&str> {
    labels(row)[SERVICE].as_str()
}
fn status(row: &Value) -> Option<&str> {
    row["State"]["Status"].as_str()
}
fn actor(row: &Value, svc: &str, paused: bool) -> Result<Actor> {
    let mismatch = || error("Snapshot stack member is not in its required state");
    if status(row) != Some(if paused { "paused" } else { "running" })
        || row["State"]["Paused"] != paused
        || row["State"]["Running"] != true
        || row["State"]["Restarting"] != false
    {
        return Err(mismatch());
    }
    Ok(Actor {
        service: svc.to_owned(),
        id: row["Id"]
            .as_str()
            .filter(|v| valid_docker_id(v))
            .ok_or_else(mismatch)?
            .to_owned(),
        started_at: row["State"]["StartedAt"]
            .as_str()
            .filter(|v| !v.is_empty())
            .ok_or_else(mismatch)?
            .to_owned(),
    })
}

struct Controller {
    broker: std::sync::Arc<Broker>,
    project: String,
    namespace: String,
}
impl Controller {
    async fn get(&self, path: &str) -> Result<Value> {
        match self
            .broker
            .docker_json(Method::GET, path, Value::Null, self.broker.config.deadline)
            .await
        {
            Ok((StatusCode::OK, value)) => Ok(value),
            _ => Err(error("Docker snapshot inventory unavailable")),
        }
    }
    async fn ids(&self) -> Result<BTreeSet<String>> {
        let list = self.get(&format!("{API}/containers/json?all=1")).await?;
        let rows = list
            .as_array()
            .ok_or(error("Invalid Docker container inventory"))?;
        let result = rows
            .iter()
            .map(|row| {
                row["Id"]
                    .as_str()
                    .filter(|id| valid_docker_id(id))
                    .map(str::to_owned)
                    .ok_or(error("Invalid Docker container ID"))
            })
            .collect::<Result<BTreeSet<_>>>()?;
        if result.len() != rows.len() {
            return Err(error("Duplicate container identity"));
        }
        Ok(result)
    }
    async fn inspect(&self, id: &str) -> Result<Value> {
        if !valid_docker_id(id) {
            return Err(error("Invalid journal container ID"));
        }
        let row = self.get(&format!("{API}/containers/{id}/json")).await?;
        if row["Id"] != id {
            return Err(error("Docker container identity changed"));
        }
        Ok(row)
    }
    async fn volumes(&self) -> Result<BTreeMap<String, Value>> {
        let response = self.get(&format!("{API}/volumes")).await?;
        if !matches!(response.get("Warnings"), None | Some(Value::Null))
            && !response["Warnings"].as_array().is_some_and(Vec::is_empty)
        {
            return Err(error("Docker returned an incomplete volume inventory"));
        }
        let rows = response["Volumes"]
            .as_array()
            .ok_or(error("Invalid volume inventory"))?;
        let mut by_name = BTreeMap::new();
        for row in rows {
            let id = row["Name"]
                .as_str()
                .filter(|v| name(v))
                .ok_or(error("Invalid Docker volume name"))?;
            if by_name.insert(id.to_owned(), row.clone()).is_some() {
                return Err(error("Duplicate volume identity"));
            }
        }
        Ok(by_name)
    }
    async fn inventory(&self, paused: &BTreeSet<String>) -> Result<Inventory> {
        let ids = self.ids().await?;
        use futures_util::{StreamExt, TryStreamExt};
        let rows: Vec<_> = futures_util::stream::iter(ids.iter().map(|id| self.inspect(id)))
            .buffer_unordered(16)
            .try_collect()
            .await?;
        let volumes = self.volumes().await?;
        let inventory = self.classify(&rows, &volumes, paused)?;
        if self.ids().await? != ids {
            return Err(error(
                "Docker container inventory changed; retry after draining",
            ));
        }
        Ok(inventory)
    }
    fn classify(
        &self,
        rows: &[Value],
        volumes: &BTreeMap<String, Value>,
        paused: &BTreeSet<String>,
    ) -> Result<Inventory> {
        let project = &self.project;
        let live = |r: &Value| !matches!(status(r), Some("exited" | "dead"));
        let mut members = BTreeMap::new();
        let mut actors = Vec::new();
        for svc in [
            "backend",
            "docker-broker",
            "maxio",
            "agentgateway",
            "postgres",
            "temporal",
        ] {
            let mut found = rows
                .iter()
                .filter(|r| live(r) && labels(r)[PROJECT] == *project && service(r) == Some(svc));
            let row = found
                .next()
                .ok_or(error("Missing live snapshot stack member"))?;
            if found.next().is_some() {
                return Err(error("Duplicate live snapshot stack member"));
            }
            actors.push(actor(row, svc, paused.contains(svc))?);
            members.insert(svc, row);
        }
        let mut core = BTreeMap::new();
        for (dataset, svc, path) in CORE {
            let id = named_mount(members[svc], path)?;
            let vol = Volume::read(
                volumes
                    .get(id)
                    .ok_or(error("Core dataset volume is missing"))?,
            )?;
            core.insert(dataset.to_owned(), vol);
        }
        if core["workflows"].name != self.namespace
            || core
                .values()
                .map(|v| &v.name)
                .collect::<BTreeSet<_>>()
                .len()
                != core.len()
        {
            return Err(error("Core dataset namespace or identity does not match"));
        }
        let mut dynamic = BTreeMap::new();
        for (id, row) in volumes {
            if dynamic_kind(row, &self.namespace)? {
                dynamic.insert(id.clone(), Volume::read(row)?);
            }
        }
        if dynamic
            .keys()
            .any(|id| core.values().any(|v| &v.name == id))
        {
            return Err(error("Core and dynamic datasets overlap"));
        }
        let all: BTreeMap<_, _> = core
            .iter()
            .map(|(key, vol)| (vol.name.as_str(), (key.as_str(), vol)))
            .chain(dynamic.values().map(|v| (v.name.as_str(), ("dynamic", v))))
            .collect();
        if all
            .values()
            .map(|(_, vol)| (vol.device, vol.inode))
            .collect::<BTreeSet<_>>()
            .len()
            != all.len()
        {
            return Err(error("Dataset directories alias each other"));
        }
        let pg_nets = members["postgres"]["NetworkSettings"]["Networks"]
            .as_object()
            .filter(|n| !n.is_empty() && !n.contains_key("host") && !n.contains_key("none"))
            .ok_or(error("Cannot establish the PostgreSQL network boundary"))?;
        let mut writer_nets = BTreeSet::new();
        for svc in ["agentgateway", "maxio"] {
            let networks = members[svc]["NetworkSettings"]["Networks"]
                .as_object()
                .filter(|n| !n.is_empty() && !n.contains_key("host") && !n.contains_key("none"))
                .ok_or(error(
                    "Cannot establish the snapshot writer network boundary",
                ))?;
            writer_nets.extend(networks.keys());
        }
        if members["postgres"]["NetworkSettings"]["Ports"]
            .as_object()
            .is_none_or(|p| p.values().any(|binding| !binding.is_null()))
        {
            return Err(error(
                "PostgreSQL must not expose a host port during snapshot",
            ));
        }
        for row in rows.iter().filter(|r| live(r)) {
            if !matches!(
                status(row),
                Some("running" | "paused" | "restarting" | "created" | "removing")
            ) {
                return Err(error("Unknown container state in snapshot inventory"));
            }
            let own = labels(row)[PROJECT] == *project;
            let svc = service(row).filter(|_| own).unwrap_or("");
            if labels(row)[DEPLOY] == self.namespace {
                return Err(error(
                    "Drain deployment jobs and installers before snapshot",
                ));
            }
            let networks = row["NetworkSettings"]["Networks"]
                .as_object()
                .ok_or(error("Cannot verify snapshot network users"))?;
            if !matches!(svc, "postgres" | "temporal")
                && networks.keys().any(|n| pg_nets.contains_key(n))
            {
                return Err(error("Unexpected container on the PostgreSQL data network"));
            }
            // Mount inspection alone misses clients that can write via S3 or
            // the gateway API. Do not assume arbitrary Compose services are safe.
            if networks.keys().any(|n| writer_nets.contains(n))
                && !matches!(
                    svc,
                    "backend"
                        | "docker-broker"
                        | "worker"
                        | "workflow-mcp"
                        | "temporal"
                        | "temporal-ui"
                        | "agentgateway"
                        | "maxio"
                        | "stt"
                        | "otel-collector"
                        | "frontend-web"
                )
            {
                return Err(error("Unexpected container on a snapshot writer network"));
            }
            if row["HostConfig"]["NetworkMode"]
                .as_str()
                .is_some_and(|mode| mode.starts_with("container:"))
            {
                // Docker gives these peers an empty Networks map. Resolve any
                // namespace-sharing manually before trusting an online snapshot.
                return Err(error(
                    "Shared container network namespaces are not supported for snapshot",
                ));
            }
            if matches!(svc, "worker" | "workflow-mcp") {
                actors.push(actor(row, svc, false)?);
            }
            for mount in mounts(row)? {
                let kind = mount["Type"]
                    .as_str()
                    .ok_or(error("Invalid mount in snapshot inventory"))?;
                if !matches!(kind, "volume" | "bind" | "tmpfs" | "image") {
                    return Err(error("Unsupported mount in snapshot inventory"));
                }
                let target = if kind == "volume" {
                    let id = mount["Name"]
                        .as_str()
                        .filter(|v| name(v))
                        .ok_or(error("Invalid container volume mount"))?;
                    all.get(id)
                } else {
                    None
                };
                let Some((dataset, vol)) = target else {
                    if matches!(kind, "bind" | "volume") {
                        let source = mount["Source"]
                            .as_str()
                            .map(Path::new)
                            .filter(|p| p.is_absolute())
                            .ok_or(error("Cannot verify mount source in snapshot inventory"))?;
                        let resolved = fs::canonicalize(source).ok();
                        if all.values().any(|(_, vol)| {
                            [Some(source), resolved.as_deref()]
                                .into_iter()
                                .flatten()
                                .any(|path| {
                                    path.starts_with(&vol.mountpoint)
                                        || vol.mountpoint.starts_with(path)
                                })
                        }) {
                            return Err(error("Unexpected mount alias into a snapshot dataset"));
                        }
                    }
                    continue;
                };
                let valid_path =
                    |path: &str, rw: bool| mount["Destination"] == path && mount["RW"] == rw;
                let allowed = CORE.iter().any(|(key, owner, path)| {
                    *key == *dataset && *owner == svc && valid_path(path, true)
                }) || match (svc, *dataset) {
                    ("backend", "maxio-data") => valid_path("/output-storage", false),
                    ("docker-broker", "projects") => valid_path("/projects", false),
                    ("docker-broker", "chat-sessions") => valid_path("/chat-sessions", true),
                    ("workflow-mcp" | "worker", "workflows") => {
                        valid_path("/workflows", true) || valid_path("/workflows", false)
                    }
                    ("worker", "artifacts") => valid_path("/artifacts", true),
                    _ => false,
                };
                if !allowed
                    || mount["Driver"] != "local"
                    || mount["Source"].as_str().map(Path::new) != Some(vol.mountpoint.as_path())
                    || !matches!(status(row), Some("running" | "paused"))
                {
                    return Err(error("Unexpected active user of a snapshot dataset"));
                }
            }
        }
        actors.sort_unstable_by(|a, b| (&a.service, &a.id).cmp(&(&b.service, &b.id)));
        Ok(Inventory {
            project: project.clone(),
            namespace: self.namespace.clone(),
            core,
            dynamic,
            actors,
        })
    }

    async fn current_writer(&self, target: &Actor) -> Result<Value> {
        if !matches!(
            target.service.as_str(),
            "maxio" | "agentgateway" | "temporal"
        ) {
            return Err(error("Invalid journal service"));
        }
        let row = self.inspect(&target.id).await?;
        if labels(&row)[PROJECT] != self.project
            || service(&row) != Some(&target.service)
            || actor(&row, &target.service, status(&row) == Some("paused"))? != *target
        {
            // A different incarnation is not ours even if Docker reused the ID after restart.
            return Err(error("Snapshot writer identity changed"));
        }
        Ok(row)
    }

    async fn transition(&self, target: &Actor, pause: bool) -> Result<()> {
        let row = self.current_writer(target).await?;
        if row["State"]["Paused"] == pause {
            return if pause {
                Err(error("Snapshot writer was already paused"))
            } else {
                Ok(())
            };
        }
        let action = if pause { "pause" } else { "unpause" };
        let path = format!("{API}/containers/{}/{action}", target.id);
        let reply = self
            .broker
            .docker_json(
                Method::POST,
                &path,
                Value::Null,
                self.broker.config.deadline,
            )
            .await;
        // Inspect even after an ambiguous Engine response. A lost reply need not
        // prevent verified recovery, nor does a successful reply prove state.
        let row = self.inspect(&target.id).await?;
        if (reply.is_ok_and(|(status, _)| status.is_success()) || !pause)
            && actor(&row, &target.service, pause)? == *target
        {
            Ok(())
        } else {
            Err(error("Snapshot writer transition not confirmed"))
        }
    }

    async fn verify(&self, journal: &Journal) -> Result<()> {
        if journal.armed != journal.targets.len() {
            return Err(error("Snapshot quiescence is incomplete"));
        }
        let paused = journal.targets.iter().map(|a| a.service.clone()).collect();
        if self.inventory(&paused).await? != journal.inventory {
            return Err(error("Snapshot stack or volume inventory changed"));
        }
        Ok(())
    }
    async fn resume(&self, journal: &Journal) -> Result<()> {
        let mut ok = true;
        for target in journal.targets[..journal.armed].iter().rev() {
            if let Err(err) = self.transition(target, false).await {
                eprintln!("Could not resume snapshot writer {}: {err}", target.service);
                ok = false;
            }
        }
        if ok {
            Ok(())
        } else {
            Err(error(
                "Snapshot recovery incomplete; keep the drain and retry resume",
            ))
        }
    }
}

fn private_dir(dir: &Path, uid: u32) -> Result<()> {
    if !dir.is_absolute() || fs::canonicalize(dir)? != dir {
        return Err(error("Use a canonical absolute snapshot directory"));
    }
    for path in dir.ancestors() {
        let meta = path.metadata()?;
        let (owner, forbidden) = if path == dir {
            (uid, 0o077)
        } else {
            (0, 0o022)
        };
        if !meta.is_dir() || meta.uid() != owner || meta.mode() & forbidden != 0 {
            return Err(error(
                "Snapshot directories must be private and root controlled",
            ));
        }
    }
    Ok(())
}

// Linux's mountinfo escapes spaces, tabs, linebreaks and literal backslashes.
// Checking the actual mount table catches nested same-device bind mounts that
// `rsync --one-file-system` by itself would still traverse.
fn decode_mountpoint(path: &[u8]) -> Result<PathBuf> {
    let mut data = Vec::new();
    let mut idx = 0;
    while idx < path.len() {
        if path[idx] == b'\\' {
            let byte = match path.get(idx + 1..idx + 4) {
                Some(b"040") => b' ',
                Some(b"011") => b'\t',
                Some(b"012") => b'\n',
                Some(b"134") => b'\\',
                _ => return Err(error("Invalid mount table escape")),
            };
            data.push(byte);
            idx += 4;
        } else {
            data.push(path[idx]);
            idx += 1;
        }
    }
    Ok(PathBuf::from(std::ffi::OsStr::from_bytes(&data)))
}

fn unmounted_tree(path: &Path, mountinfo: &[u8]) -> Result<()> {
    if mountinfo.is_empty() {
        return Err(error("Cannot verify the host mount table"));
    }
    for line in mountinfo
        .split(|b| *b == b'\n')
        .filter(|line| !line.is_empty())
    {
        let field = line
            .split(|b| *b == b' ')
            .nth(4)
            .ok_or(error("Invalid host mount table"))?;
        if decode_mountpoint(field)?.starts_with(path) {
            return Err(error("Mounted filesystem inside a snapshot source"));
        }
    }
    Ok(())
}

fn check_tree(root: &Path) -> Result<()> {
    unmounted_tree(root, &fs::read("/proc/self/mountinfo")?)?;
    let mut stack = vec![root.to_owned()];
    while let Some(dir) = stack.pop() {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            if kind.is_dir() {
                stack.push(entry.path());
            } else if !kind.is_file() && !kind.is_symlink() {
                return Err(error("Special file in dynamic snapshot source"));
            }
        }
    }
    Ok(())
}

fn rsync_arguments(source: &Path, target: &Path, verify: bool) -> Vec<std::ffi::OsString> {
    let mut args = [
        "-aHAXSx",
        "--no-devices",
        "--no-specials",
        "--numeric-ids",
        "--checksum",
        "--delete",
        "--timeout=120",
    ]
    .into_iter()
    .map(Into::into)
    .collect::<Vec<_>>();
    if verify {
        args.extend(["--dry-run".into(), "--itemize-changes".into()]);
    }
    args.push("--".into());
    for path in [source, target] {
        let mut slash = path.as_os_str().to_owned();
        slash.push("/");
        args.push(slash);
    }
    args
}

async fn rsync(binary: &Path, source: &Path, target: &Path, verify: bool) -> Result<()> {
    // No shell, host execution only, and no caller-selected binary or flags.
    // A pipe plus a one-byte read detects differences without retaining paths
    // or file contents in logs or controller memory.
    let mut child = tokio::process::Command::new(binary)
        .env_clear()
        .env("LC_ALL", "C")
        .args(rsync_arguments(source, target, verify))
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .stdout(if verify {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .kill_on_drop(true)
        .spawn()?;
    let result = tokio::time::timeout(Duration::from_secs(7200), async {
        if let Some(mut stdout) = child.stdout.take() {
            use tokio::io::AsyncReadExt;
            if stdout.read(&mut [0]).await? != 0 {
                let _ = child.kill().await;
                return Err(error("Dynamic volume copy does not match its source"));
            }
        }
        if !child.wait().await?.success() {
            return Err(error("Dynamic volume transfer failed"));
        }
        Ok(())
    })
    .await;
    match result {
        Ok(result) => result,
        Err(_) => {
            let _ = child.kill().await;
            Err(error("Dynamic volume transfer timed out"))
        }
    }
}

async fn copy_dynamic(
    binary: &Path,
    inventory: &Inventory,
    output: &Path,
    uid: u32,
) -> Result<tempfile::TempDir> {
    let parent = output.parent().ok_or(error("No capture parent"))?;
    private_dir(parent, uid)?;
    if !output
        .file_name()
        .and_then(|v| v.to_str())
        .is_some_and(name)
        || output.symlink_metadata().is_ok()
    {
        return Err(error(
            "Capture requires a new directory with a safe basename",
        ));
    }
    if inventory
        .core
        .values()
        .chain(inventory.dynamic.values())
        .any(|vol| parent.starts_with(&vol.mountpoint))
    {
        return Err(error("Capture target overlaps a source dataset"));
    }
    let temp = tempfile::Builder::new()
        .prefix(".snapshot-incoming-")
        .permissions(std::os::unix::fs::PermissionsExt::from_mode(0o700))
        .tempdir_in(parent)?;
    for vol in inventory.dynamic.values() {
        // The entire tree is copied, including dotfiles and the dataset root's
        // metadata. The surrounding private directory stays 0700 throughout.
        let target = temp.path().join(&vol.name);
        fs::create_dir(&target)?;
        check_tree(&vol.mountpoint)?;
        rsync(binary, &vol.mountpoint, &target, false).await?;
        check_tree(&vol.mountpoint)?;
        rsync(binary, &vol.mountpoint, &target, true).await?;
    }
    rustix::fs::syncfs(File::open(temp.path())?)?;
    Ok(temp)
}

struct State {
    dir: PathBuf,
    _lock: File,
}
impl State {
    fn open(dir: &Path) -> Result<Self> {
        private_dir(dir, geteuid().as_raw())?;
        let lock = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o600)
            .open(dir.join("docker-snapshot.lock"))?;
        flock(&lock, FlockOperation::NonBlockingLockExclusive)?;
        Ok(Self {
            dir: dir.to_owned(),
            _lock: lock,
        })
    }
    fn read(&self) -> Result<Option<Journal>> {
        let mut file = match File::open(self.dir.join("docker-snapshot.json")) {
            Ok(file) => file,
            Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(err) => return Err(err),
        };
        let mut bytes = Vec::new();
        (&mut file).take(LIMIT + 1).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > LIMIT {
            return Err(error("Snapshot recovery journal is too large"));
        }
        serde_json::from_slice(&bytes)
            .map(Some)
            .map_err(|_| error("Invalid snapshot recovery journal"))
    }
    fn save(&self, journal: &Journal) -> Result<()> {
        let bytes = serde_json::to_vec(journal)?;
        if bytes.len() as u64 > LIMIT {
            return Err(error("Snapshot recovery journal is too large"));
        }
        let mut temp = tempfile::NamedTempFile::new_in(&self.dir)?;
        temp.write_all(&bytes)?;
        temp.as_file().sync_all()?;
        temp.persist(self.dir.join("docker-snapshot.json"))?;
        File::open(&self.dir)?.sync_all()
    }
    fn clear(&self) -> Result<()> {
        fs::remove_file(self.dir.join("docker-snapshot.json"))?;
        File::open(&self.dir)?.sync_all()
    }
}

/// See `SNAPSHOT_CONTROLLER.md`. Only invoke under the host controller's drain.
pub async fn run(
    command: &str,
    state: &Path,
    destination: Option<&Path>,
    socket: PathBuf,
    project: String,
    namespace: String,
) -> Result<Value> {
    if !matches!(
        command,
        "inventory" | "quiesce" | "quiesce-temporal" | "check" | "resume" | "capture-dynamic"
    ) || (command == "capture-dynamic") != destination.is_some()
        || !socket.is_absolute()
        || !name(&project)
        || !name(&namespace)
    {
        return Err(error(
            "Invalid private snapshot controller configuration or command",
        ));
    }
    if geteuid().as_raw() != 0 {
        return Err(error("Snapshot control must run as host root"));
    }
    let state = State::open(state)?;
    execute(command, &state, destination, socket, project, namespace).await
}

async fn execute(
    command: &str,
    state: &State,
    destination: Option<&Path>,
    socket: PathBuf,
    project: String,
    namespace: String,
) -> Result<Value> {
    let config = Config::new(
        socket,
        "private-snapshot-cli",
        &namespace,
        Duration::from_secs(30),
    )
    .map_err(io::Error::other)?
    .with_api_negotiation();
    let controller = Controller {
        broker: new_state(config),
        project,
        namespace,
    };
    let existing = state.read()?;
    if let Some(journal) = &existing {
        if journal.version != 1
            || journal.inventory.project != controller.project
            || journal.inventory.namespace != controller.namespace
            || journal.targets.len() < 2
            || journal.targets.len() > 3
            || journal.armed > journal.targets.len()
            || !journal
                .targets
                .iter()
                .zip(["agentgateway", "maxio", "temporal"])
                .all(|(a, service)| a.service == service && journal.inventory.actors.contains(a))
        {
            return Err(error(
                "Snapshot journal belongs to another project or protocol",
            ));
        }
    }
    match (command, existing) {
        ("inventory", None) => Ok(
            json!({"format":1,"state":"inventory","inventory":controller.inventory(&BTreeSet::new()).await?}),
        ),
        ("quiesce" | "quiesce-temporal", None) => {
            let inventory = controller.inventory(&BTreeSet::new()).await?;
            let targets = ["agentgateway", "maxio", "temporal"]
                .into_iter()
                .filter(|svc| *svc != "temporal" || command == "quiesce-temporal")
                .map(|svc| {
                    inventory
                        .actors
                        .iter()
                        .find(|a| a.service == svc)
                        .expect("required actor")
                        .clone()
                })
                .collect();
            let mut journal = Journal {
                version: 1,
                inventory,
                targets,
                armed: 0,
            };
            let result = async {
                for idx in 0..journal.targets.len() {
                    let target = &journal.targets[idx];
                    if controller.current_writer(target).await?["State"]["Paused"] != false {
                        return Err(error("Snapshot writer was already paused"));
                    }
                    // A lost reply can hide a successful pause. Record intent first,
                    // but never try to recover actors this execution didn't reach.
                    journal.armed = idx + 1;
                    if let Err(err) = state.save(&journal) {
                        journal.armed = idx;
                        return Err(err);
                    }
                    controller.transition(target, true).await?;
                }
                controller.verify(&journal).await
            }
            .await;
            if let Err(err) = result {
                controller.resume(&journal).await?;
                if state.read()?.is_some() {
                    state.clear()?;
                }
                return Err(err);
            }
            Ok(json!({"format":1,"state":"quiesced","inventory":journal.inventory}))
        }
        ("check", Some(journal)) => {
            controller.verify(&journal).await?;
            Ok(json!({"format":1,"state":"quiesced","inventory":journal.inventory}))
        }
        ("capture-dynamic", Some(journal)) => {
            controller.verify(&journal).await?;
            let path = destination.ok_or(error("Capture requires a private staging directory"))?;
            let uid = geteuid().as_raw();
            let staged =
                copy_dynamic(Path::new("/usr/bin/rsync"), &journal.inventory, path, uid).await?;
            controller.verify(&journal).await?;
            rustix::fs::renameat_with(
                rustix::fs::CWD,
                staged.path(),
                rustix::fs::CWD,
                path,
                rustix::fs::RenameFlags::NOREPLACE,
            )?;
            File::open(path.parent().expect("validated capture parent"))?.sync_all()?;
            Ok(json!({"format":1,"state":"captured","inventory":journal.inventory}))
        }
        ("resume", Some(journal)) => {
            controller.resume(&journal).await?;
            state.clear()?;
            Ok(json!({"format":1,"state":"resumed"}))
        }
        ("resume", None) => Ok(json!({"format":1,"state":"resumed"})),
        _ => Err(error(
            "Unexpected snapshot phase; check or resume the active journal",
        )),
    }
}
