use super::*;
use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{Request, State as AxumState},
    response::{IntoResponse, Response},
};
use std::sync::{Arc, Mutex};
use tokio::net::UnixListener;
use tower::ServiceExt;

const PROJECT_NAME: &str = "chosen-app";
const NAMESPACE: &str = "chosen-workflows";

struct Fixture {
    daemon: Arc<Mutex<Daemon>>,
    task: tokio::task::JoinHandle<()>,
    state: State,
    root: tempfile::TempDir,
}
#[derive(Default)]
struct Daemon {
    values: BTreeMap<String, Value>,
    volumes: BTreeMap<String, Value>,
    mutations: Vec<(String, String)>,
    refuse_pause: Option<String>,
    refuse_resume: Option<String>,
    change_inventory_after_pause: bool,
}

fn container(id: &str, service: &str, project: &str, networks: Value) -> Value {
    json!({"Id":id,"Config":{"Labels":{(PROJECT):project,(SERVICE):service}},
        "State":{"Status":"running","Running":true,"Paused":false,"Restarting":false,"StartedAt":"2026-07-18T10:00:00Z"},
        "NetworkSettings":{"Networks":networks,"Ports":{}},"Mounts":[]})
}

fn volume(root: &Path, id: &str, labels: Value) -> Value {
    let path = root.join("volumes").join(id).join("_data");
    fs::create_dir_all(&path).unwrap();
    json!({"Name":id,"Driver":"local","Scope":"local","Options":null,"Mountpoint":path,"Labels":labels,
            "CreatedAt":"2026-07-18T10:00:00Z"})
}

fn mount(v: &Value, destination: &str, rw: bool) -> Value {
    json!({"Type":"volume","Name":v["Name"],"Source":v["Mountpoint"],"Destination":destination,"RW":rw,"Driver":"local"})
}

fn revision_volume(root: &Path, kind: &str, revision: &str, namespace: &str) -> Value {
    let hash = short_hash(namespace.as_bytes(), 12);
    let name = format!("nautionette-{kind}-{hash}-{revision}");
    volume(
        root,
        &name,
        json!({(DEPLOY):namespace,(format!("nautionette.{kind}")):revision}),
    )
}

async fn daemon(AxumState(state): AxumState<Arc<Mutex<Daemon>>>, request: Request) -> Response {
    let mut d = state.lock().unwrap();
    let path = request.uri().path();
    let method = request.method();
    let reply = |value: Value| axum::Json(value).into_response();
    if method == Method::GET && path == "/version" {
        return reply(json!({"ApiVersion":"1.45","MinAPIVersion":"1.24"}));
    }
    if method == Method::GET && path == "/v1.45/containers/json" {
        assert_eq!(request.uri().query(), Some("all=1"));
        return reply(json!(
            d.values
                .keys()
                .map(|id| json!({"Id": id}))
                .collect::<Vec<_>>()
        ));
    }
    if method == Method::GET && path == "/v1.45/volumes" {
        return reply(json!({"Volumes":d.volumes.values().collect::<Vec<_>>(),"Warnings":null}));
    }
    let (id, action) = path
        .strip_prefix("/v1.45/containers/")
        .and_then(|p| p.split_once('/'))
        .expect("fixed Docker endpoint");
    if method == Method::GET && action == "json" {
        return d
            .values
            .get(id)
            .map(|v| reply(v.clone()))
            .unwrap_or_else(|| StatusCode::NOT_FOUND.into_response());
    }
    assert_eq!(method, Method::POST);
    assert!(matches!(action, "pause" | "unpause"));
    let svc = service(&d.values[id]).unwrap().to_owned();
    d.mutations.push((svc.clone(), action.to_owned()));
    let pause = action == "pause";
    if (pause && d.refuse_pause.as_ref() == Some(&svc))
        || (!pause && d.refuse_resume.as_ref() == Some(&svc))
    {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    }
    d.values.get_mut(id).unwrap()["State"]["Paused"] = json!(pause);
    d.values.get_mut(id).unwrap()["State"]["Status"] =
        json!(if pause { "paused" } else { "running" });
    if pause && svc == "maxio" && d.change_inventory_after_pause {
        let volume = d
            .volumes
            .values_mut()
            .find(|v| v["Labels"][DEPLOY] == NAMESPACE)
            .unwrap();
        volume["CreatedAt"] = json!("a replacement");
    }
    StatusCode::NO_CONTENT.into_response()
}

impl Fixture {
    async fn new() -> Self {
        let root = tempfile::tempdir().unwrap();
        let dir = root.path().join("state");
        fs::create_dir(&dir).unwrap();
        let state = State {
            dir,
            _lock: File::open(root.path()).unwrap(),
        };
        let mut d = Daemon::default();
        let services = [
            "backend",
            "docker-broker",
            "maxio",
            "agentgateway",
            "postgres",
            "temporal",
            "frontend-web",
            "worker",
            "workflow-mcp",
        ];
        let id = |service: &str| {
            format!(
                "{:064x}",
                services.iter().position(|name| *name == service).unwrap() + 1
            )
        };
        for svc in services {
            let networks = if matches!(svc, "postgres" | "temporal") {
                json!({"chosen-data":{}})
            } else {
                json!({"chosen-internal":{}})
            };
            let id = id(svc);
            d.values
                .insert(id.clone(), container(&id, svc, PROJECT_NAME, networks));
        }
        for (dataset, svc, destination) in CORE {
            let name = format!("chosen-{dataset}");
            let v = volume(root.path(), &name, Value::Null);
            d.values.get_mut(&id(svc)).unwrap()["Mounts"]
                .as_array_mut()
                .unwrap()
                .push(mount(&v, destination, true));
            d.volumes.insert(name, v);
        }
        for (svc, vol, dest, rw) in [
            ("backend", "maxio-data", "/output-storage", false),
            ("worker", "workflows", "/workflows", true),
            ("docker-broker", "chat-sessions", "/chat-sessions", true),
        ] {
            let m = mount(&d.volumes[&format!("chosen-{vol}")], dest, rw);
            d.values.get_mut(&id(svc)).unwrap()["Mounts"]
                .as_array_mut()
                .unwrap()
                .push(m);
        }
        for (kind, revision, namespace) in [
            ("package", format!("pkgr_{}", "a".repeat(32)), NAMESPACE),
            ("artcraft", format!("art_{}", "b".repeat(32)), NAMESPACE),
            ("package", "c".repeat(32), "different-deployment"),
        ] {
            let v = revision_volume(root.path(), kind, &revision, namespace);
            d.volumes.insert(v["Name"].as_str().unwrap().to_owned(), v);
        }
        let daemon_state = Arc::new(Mutex::new(d));
        let listener = UnixListener::bind(root.path().join("docker.sock")).unwrap();
        let app = Router::new()
            .fallback(daemon)
            .with_state(daemon_state.clone());
        let task = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        Self {
            daemon: daemon_state,
            task,
            state,
            root,
        }
    }
    async fn run(&self, cmd: &str) -> Result<Value> {
        execute(
            cmd,
            &self.state,
            None,
            self.root.path().join("docker.sock"),
            PROJECT_NAME.into(),
            NAMESPACE.into(),
        )
        .await
    }
    fn mutations(&self) -> Vec<String> {
        self.daemon
            .lock()
            .unwrap()
            .mutations
            .iter()
            .map(|(svc, action)| format!("{svc}:{action}"))
            .collect()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        self.task.abort();
    }
}

#[tokio::test]
async fn only_our_artifacts_and_writers_are_selected() {
    let fx = Fixture::new().await;
    let result = fx.run("inventory").await.unwrap();
    let core = result["inventory"]["core"].as_object().unwrap();
    assert_eq!(core.len(), 8);
    assert_eq!(core["workflows"]["name"], NAMESPACE);
    let dynamic = result["inventory"]["dynamic"].as_object().unwrap();
    assert_eq!(dynamic.len(), 2);
    assert!(
        dynamic
            .keys()
            .any(|n| n.starts_with("nautionette-package-"))
    );
    assert!(
        dynamic
            .keys()
            .any(|n| n.starts_with("nautionette-artcraft-"))
    );
    assert!(fx.mutations().is_empty());
    fx.run("quiesce").await.unwrap();
    assert!(fx.run("quiesce").await.is_err());
    assert_eq!(fx.run("check").await.unwrap()["state"], "quiesced");
    assert_eq!(fx.mutations(), ["agentgateway:pause", "maxio:pause"]);
    fx.run("resume").await.unwrap();
    fx.run("resume").await.unwrap();
    assert_eq!(
        fx.mutations(),
        [
            "agentgateway:pause",
            "maxio:pause",
            "maxio:unpause",
            "agentgateway:unpause"
        ]
    );
    fx.run("quiesce-temporal").await.unwrap();
    fx.run("resume").await.unwrap();
    assert_eq!(
        &fx.mutations()[4..],
        [
            "agentgateway:pause",
            "maxio:pause",
            "temporal:pause",
            "temporal:unpause",
            "maxio:unpause",
            "agentgateway:unpause"
        ]
    );
}

#[tokio::test]
async fn foreign_mount_malformed_local_volume_and_unknown_database_peer_all_fail_before_mutation() {
    for case in [
        "read-only-volume",
        "bind-alias",
        "data-network",
        "writer-network",
        "installer",
        "bad-label",
        "driver-options",
        "already-paused",
    ] {
        let fx = Fixture::new().await;
        {
            let mut d = fx.daemon.lock().unwrap();
            let id = "f".repeat(64);
            let mut row = container(&id, "untrusted", "another-app", json!({}));
            let v = d
                .volumes
                .values_mut()
                .find(|v| v["Labels"][DEPLOY] == NAMESPACE)
                .unwrap();
            match case {
                "read-only-volume" => row["Mounts"] = json!([mount(v, "/foreign", false)]),
                "bind-alias" => {
                    row["Mounts"] = json!([{"Type":"bind","Source":Path::new(v["Mountpoint"].as_str().unwrap()).parent(),"Destination":"/foreign","RW":true}])
                }
                "data-network" => row["NetworkSettings"]["Networks"] = json!({"chosen-data":{}}),
                "writer-network" => {
                    row["NetworkSettings"]["Networks"] = json!({"chosen-internal":{}})
                }
                "installer" => row["Config"]["Labels"][DEPLOY] = json!(NAMESPACE),
                "bad-label" => v["Labels"] = Value::Null,
                "driver-options" => v["Options"] = json!({"type":"nfs"}),
                "already-paused" => {
                    let maxio = d
                        .values
                        .values_mut()
                        .find(|row| service(row) == Some("maxio"))
                        .unwrap();
                    maxio["State"]["Status"] = json!("paused");
                    maxio["State"]["Paused"] = json!(true);
                }
                _ => unreachable!(),
            }
            d.values.insert(id, row);
        }
        assert!(fx.run("quiesce").await.is_err(), "{case}");
        assert!(fx.mutations().is_empty(), "{case}");
        assert!(fx.state.read().unwrap().is_none(), "{case}");
    }
}

#[tokio::test]
async fn failed_pause_and_inventory_drift_unwind_reached_writers() {
    let fx = Fixture::new().await;
    fx.daemon.lock().unwrap().refuse_pause = Some("maxio".into());
    assert!(fx.run("quiesce-temporal").await.is_err());
    assert!(fx.state.read().unwrap().is_none());
    assert_eq!(
        fx.mutations(),
        ["agentgateway:pause", "maxio:pause", "agentgateway:unpause"]
    );
    {
        let mut d = fx.daemon.lock().unwrap();
        d.refuse_pause = None;
        d.change_inventory_after_pause = true;
    }
    assert!(fx.run("quiesce").await.is_err());
    assert_eq!(
        &fx.mutations()[3..],
        [
            "agentgateway:pause",
            "maxio:pause",
            "maxio:unpause",
            "agentgateway:unpause"
        ]
    );
    assert!(fx.state.read().unwrap().is_none());
}

#[tokio::test]
async fn incomplete_resume_keeps_journal_for_retry_and_never_unpauses_a_restarted_actor() {
    let fx = Fixture::new().await;
    fx.run("quiesce").await.unwrap();
    fx.daemon.lock().unwrap().refuse_resume = Some("maxio".into());
    assert!(fx.run("resume").await.is_err());
    assert!(fx.state.read().unwrap().is_some());
    fx.daemon.lock().unwrap().refuse_resume = None;
    fx.run("resume").await.unwrap();
    assert_eq!(
        fx.mutations()
            .iter()
            .filter(|s| *s == "agentgateway:unpause")
            .count(),
        1
    );
    fx.run("quiesce").await.unwrap();
    {
        let mut d = fx.daemon.lock().unwrap();
        let maxio = d
            .values
            .values_mut()
            .find(|r| service(r) == Some("maxio"))
            .unwrap();
        maxio["State"]["StartedAt"] = json!("different incarnation");
    }
    assert!(fx.run("check").await.is_err());
    let before = fx.mutations().len();
    assert!(fx.run("resume").await.is_err());
    assert_eq!(&fx.mutations()[before..], ["agentgateway:unpause"]);
    assert!(fx.state.read().unwrap().is_some());
}

#[tokio::test]
async fn control_is_not_a_broker_http_route() {
    let cfg = Config::new(
        PathBuf::from("/nonexistent.sock"),
        "private-token",
        NAMESPACE,
        Duration::from_secs(1),
    )
    .unwrap();
    let router = crate::broker(cfg);
    for path in [
        "/snapshot-controller",
        "/snapshot/quiesce",
        "/snapshot/capture-dynamic",
    ] {
        let request = Request::post(path)
            .header("x-internal-token", "private-token")
            .body(Body::empty())
            .unwrap();
        let response = router.clone().oneshot(request).await.unwrap();
        assert_eq!(response.status(), StatusCode::NOT_FOUND);
        let body = to_bytes(response.into_body(), 1024).await.unwrap();
        assert!(body.is_empty());
    }
}

#[tokio::test]
#[ignore = "requires rsync with ACL and xattr support; run explicitly on a Linux host"]
async fn copies_dotfiles_symlinks_hardlinks_and_xattrs_and_detects_differences() {
    let binary = std::env::var_os("TEST_SNAPSHOT_RSYNC")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/usr/bin/rsync"));
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("source");
    let target = temp.path().join("target");
    for dir in [&source, &target] {
        fs::create_dir(dir).unwrap();
    }
    fs::write(source.join(".contents"), b"file bytes").unwrap();
    fs::hard_link(source.join(".contents"), source.join("hardlink")).unwrap();
    std::os::unix::fs::symlink("/does/not/exist", source.join("symbolic")).unwrap();
    rustix::fs::setxattr(
        source.join(".contents"),
        "user.snapshot",
        b"metadata",
        rustix::fs::XattrFlags::empty(),
    )
    .unwrap();
    rsync(&binary, &source, &target, false).await.unwrap();
    rsync(&binary, &source, &target, true).await.unwrap();
    assert_eq!(fs::read(target.join(".contents")).unwrap(), b"file bytes");
    assert_eq!(
        fs::read_link(target.join("symbolic")).unwrap(),
        Path::new("/does/not/exist")
    );
    assert_eq!(
        fs::metadata(target.join(".contents")).unwrap().ino(),
        fs::metadata(target.join("hardlink")).unwrap().ino()
    );
    let mut xattr = [0; 16];
    let len =
        rustix::fs::getxattr(target.join(".contents"), "user.snapshot", &mut xattr[..]).unwrap();
    assert_eq!(&xattr[..len], b"metadata");
    fs::write(target.join(".contents"), b"different!").unwrap();
    assert!(rsync(&binary, &source, &target, true).await.is_err());
}

#[test]
fn rejects_nested_mounts_and_special_files_but_does_not_follow_symlinks() {
    let path = Path::new("/example/volume space/_data");
    assert!(
        unmounted_tree(
            path,
            b"82 28 0:16 / /example/volume\\040space/_data/sub rw - ext4 /dev/sda rw\n"
        )
        .is_err()
    );
    assert!(
        unmounted_tree(
            path,
            b"82 28 0:16 / /example/volume\\040space rw - ext4 /dev/sda rw\n"
        )
        .is_ok()
    );
    let temp = tempfile::tempdir().unwrap();
    std::os::unix::fs::symlink("/does/not/exist", temp.path().join("link")).unwrap();
    assert!(check_tree(temp.path()).is_ok());
    let _socket = std::os::unix::net::UnixListener::bind(temp.path().join("socket")).unwrap();
    assert!(check_tree(temp.path()).is_err());
    let args = rsync_arguments(Path::new("/dot root"), Path::new("/copy"), true);
    assert!(args.contains(&"-aHAXSx".into()));
    assert!(args.contains(&"--checksum".into()));
    assert_eq!(&args[args.len() - 3..], ["--", "/dot root/", "/copy/"]);
}
