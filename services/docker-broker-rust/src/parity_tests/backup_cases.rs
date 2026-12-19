//! Behavioral tests for single-socket Rust broker backup & restore orchestration.
//! Exercises real HTTP routes + real Rust Engine against the Unix fake Docker daemon.
use super::*;
use crate::backup::BackupConfig;
use std::path::Path;

const DESTINATION_PASSWORD: &str = "destination ' \\ password\nwith unicode ä";

fn seed_stack(
    d: &mut Daemon,
    project: &str,
    environment: &str,
    release: &str,
) -> BTreeMap<String, String> {
    let services = [
        ("backend", 3720),
        ("docker-broker", 10),
        ("worker", 60),
        ("agentgateway", 30),
        ("workflow-mcp", 30),
        ("temporal", 30),
        ("maxio", 30),
        ("postgres", 30),
    ];
    let mut ids = BTreeMap::new();
    for (svc, stop_timeout) in services {
        let id = next_id(d);
        let mut mounts = Vec::new();
        for (key, msvc, dest) in [
            ("backend-data", "backend", "/data"),
            ("agentgateway-data", "agentgateway", "/data"),
            ("postgres-data", "postgres", "/var/lib/postgresql/data"),
            ("workflows", "backend", "/workflows"),
            ("artifacts", "backend", "/artifacts"),
            ("projects", "backend", "/projects"),
            ("chat-sessions", "backend", "/chat-sessions"),
            ("maxio-data", "maxio", "/data"),
        ] {
            if msvc == svc {
                let vname = format!("{project}-{key}");
                d.volumes
                    .entry(vname.clone())
                    .or_insert_with(|| json!({"Name": vname, "Labels": {}}));
                mounts.push(
                    json!({"Type": "volume", "Name": vname, "Destination": dest, "RW": true}),
                );
            }
        }
        if svc == "backend" {
            let arch = format!("{project}_backup-archives");
            d.volumes
                .entry(arch.clone())
                .or_insert_with(|| json!({"Name": arch, "Labels": {}}));
            mounts.push(json!({
                "Type": "volume",
                "Name": arch,
                "Destination": "/var/lib/denkzeug-backup/archives",
                "RW": true,
            }));
        }
        let mut env = vec![
            format!("APP_ENVIRONMENT={environment}"),
            format!("APP_RELEASE_TAG={release}"),
        ];
        if svc == "backend" {
            env.push("BACKUP_SCRATCH_DIR=/var/lib/denkzeug-backup/archives".into());
        }
        if matches!(svc, "postgres" | "temporal") {
            env.push("POSTGRES_USER=temporal".into());
            let key = if svc == "postgres" {
                "POSTGRES_PASSWORD"
            } else {
                "POSTGRES_PWD"
            };
            env.push(format!("{key}={DESTINATION_PASSWORD}"));
        }
        let hostname = if svc == "docker-broker" {
            format!("{project}-broker")
        } else {
            format!("{project}-{svc}")
        };
        d.containers.insert(
            id.clone(),
            json!({
                "Id": id,
                "Name": format!("/{project}-{svc}-1"),
                "Image": format!("sha256:{}", "1".repeat(64)),
                "Config": {
                    "Hostname": hostname,
                    "Labels": {
                        "com.docker.compose.project": project,
                        "com.docker.compose.service": svc,
                    },
                    "Env": env,
                    "StopTimeout": stop_timeout,
                },
                "HostConfig": {
                    "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}
                },
                "Mounts": mounts,
                "State": {
                    "Status": "running",
                    "Running": true,
                    "Paused": false,
                    "ExitCode": 0,
                    "Health": {"Status": "healthy"},
                },
                "Created": 1,
            }),
        );
        ids.insert(svc.to_owned(), id);
    }
    ids
}

fn backup_fixture(f: &Fixture, project: &str) -> (Arc<Broker>, PathBuf) {
    let control = f.root.path().join("backup-control");
    std::fs::create_dir_all(&control).unwrap();
    let tools_ctx = f.root.path().join("backup-tools-ctx");
    std::fs::create_dir_all(&tools_ctx).unwrap();
    std::fs::write(tools_ctx.join("Dockerfile"), "FROM scratch\n").unwrap();

    let cfg = f.worker_settings().with_local_backup(BackupConfig {
        docker_self: format!("{project}-broker"),
        project_override: Some(project.to_owned()),
        control_dir: control.clone(),
        tools_context: tools_ctx,
        tools_image_prefix: "nautionette/backup-tools".into(),
        tools_image_override: Some("nautionette/backup-tools:test".into()),
        staging_volume_override: None,
        archives_volume_override: None,
    });
    let state = f.state(cfg);
    state.provision_backup_control();
    (state, control)
}

fn lock_control_files(control: &Path, job_id: &str) -> Vec<std::os::fd::OwnedFd> {
    use rustix::fs::{FlockOperation, Mode, OFlags, flock, open};
    std::fs::write(control.join("phase"), b"read-only").unwrap();
    std::fs::write(
        control.join("job.json"),
        json!({"id": job_id, "status": "capturing"}).to_string(),
    )
    .unwrap();
    let mut guards = Vec::new();
    for name in ["coordinator.lock", "work.lock", "mutation.lock"] {
        let fd = open(
            control.join(name),
            OFlags::CREATE | OFlags::RDWR | OFlags::CLOEXEC,
            Mode::from_raw_mode(0o600),
        )
        .unwrap();
        flock(&fd, FlockOperation::NonBlockingLockExclusive).unwrap();
        guards.push(fd);
    }
    guards
}

async fn post_json(app: &Router, path: &str, body: Value) -> (StatusCode, Value) {
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method(Method::POST)
                .uri(path)
                .header("x-internal-token", "test-token")
                .header("content-type", "application/json")
                .body(Body::from(body.to_string()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let raw = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let parsed: Value = serde_json::from_slice(&raw).unwrap_or(Value::Null);
    (status, parsed)
}

async fn get_json(app: &Router, path: &str) -> (StatusCode, Value) {
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method(Method::GET)
                .uri(path)
                .header("x-internal-token", "test-token")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let raw = to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    let parsed: Value = serde_json::from_slice(&raw).unwrap_or(Value::Null);
    (status, parsed)
}

#[tokio::test]
async fn startup_recovery_only_restarts_proven_safe_journals() {
    for case in [
        "capture",
        "stopping",
        "restart_safe",
        "applying",
        "legacy",
        "corrupt",
        "restart_fails",
    ] {
        let f = Fixture::new().await;
        let (state, control) = backup_fixture(&f, "proj-stage");
        let id = {
            let mut d = f.daemon.lock().unwrap();
            let ids = seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
            let svc = if case == "capture" {
                "postgres"
            } else {
                "backend"
            };
            let id = ids[svc].clone();
            d.containers.get_mut(&id).unwrap()["State"] =
                json!({"Status": "exited", "Running": false, "Health": {"Status": "healthy"}});
            for project in ["proj-stage", "proj-prod"] {
                let helper = next_id(&mut d);
                d.containers.insert(helper.clone(), json!({"Id": helper, "Config": {"Labels": {"com.docker.compose.project": project, "denkzeug.backup.helper": "true"}}}));
            }
            if case == "restart_fails" {
                d.fail
                    .push(("POST".into(), format!("/containers/{id}/start"), 500, 1));
            }
            id
        };
        let is_capture = case == "capture";
        let mut journal = json!({
            "project": "proj-stage", "operation": if is_capture { "capture" } else { "restore" },
            "phase": if matches!(case, "applying" | "restart_safe") { case } else { "stopping" },
            "services": [{"id": id, "service": if is_capture { "postgres" } else { "backend" }, "restart": "unless-stopped", "grace": 90}],
            "updated_at": 1.0, "safety_snapshot": "safety-id"
        });
        if case == "legacy" {
            journal.as_object_mut().unwrap().remove("operation");
        }
        let raw = if case == "corrupt" {
            "{broken".to_owned()
        } else {
            journal.to_string()
        };
        let path = control.join(".broker-live-capture.json");
        std::fs::write(&path, &raw).unwrap();
        if is_capture {
            std::fs::write(control.join("job.json"), r#"{"status":"capturing"}"#).unwrap();
        } else {
            std::fs::write(
                control.join(".broker-restore-status.json"),
                r#"{"id":"restore-id","status":"applying"}"#,
            )
            .unwrap();
        }
        state.recover_backup_on_startup().await;
        let app = router_for_state(state.clone());
        let (_, status) = get_json(&app, "/backup/status").await;
        let safe = matches!(case, "capture" | "stopping" | "restart_safe");
        assert_eq!(path.exists(), !safe, "{case}");
        assert_eq!(status["maintenance"], !safe, "{case}");
        assert!(status["progress"].is_null(), "{case}");
        if !safe {
            assert_eq!(std::fs::read_to_string(&path).unwrap(), raw);
            let (_, reply) = post_json(&app, "/backup/release", json!({})).await;
            assert_eq!(reply["ok"], false);
            assert_eq!(std::fs::read(control.join("phase")).unwrap(), b"read-only");
        }
        if is_capture {
            let job: Value =
                serde_json::from_slice(&std::fs::read(control.join("job.json")).unwrap()).unwrap();
            assert_eq!(job["status"], "failed");
        } else {
            assert_eq!(status["restore"]["id"], "restore-id");
            assert_eq!(status["restore"]["status"], "failed");
            assert_eq!(
                status["restore"]["stage"],
                if safe {
                    "interrupted"
                } else {
                    "recovery_required"
                }
            );
            assert!(status["restore"]["finished_at"].is_number());
        }
        let d = f.daemon.lock().unwrap();
        assert_eq!(d.containers[&id]["State"]["Running"], safe, "{case}");
        assert_eq!(
            d.containers
                .values()
                .filter(|c| c["Config"]["Labels"]["denkzeug.backup.helper"] == "true")
                .count(),
            1
        );
    }
}

#[tokio::test]
async fn startup_finishes_interrupted_verification_and_packaging_without_a_journal() {
    let f = Fixture::new().await;
    seed_stack(
        &mut f.daemon.lock().unwrap(),
        "proj-stage",
        "staging",
        "v1.35.0",
    );
    let (state, control) = backup_fixture(&f, "proj-stage");
    std::fs::write(
        control.join(".broker-restore-status.json"),
        r#"{"status":"verifying"}"#,
    )
    .unwrap();
    std::fs::write(control.join("job.json"), r#"{"status":"packaging"}"#).unwrap();
    state.recover_backup_on_startup().await;
    let (_, status) = get_json(&router_for_state(state), "/backup/status").await;
    assert_eq!(status["restore"]["status"], "verify_failed");
    let job: Value =
        serde_json::from_slice(&std::fs::read(control.join("job.json")).unwrap()).unwrap();
    assert_eq!(job["status"], "failed");
    assert_eq!(std::fs::read(control.join("phase")).unwrap(), b"open");
}

#[tokio::test]
async fn restore_and_capture_reject_a_pending_deployment() {
    let f = Fixture::new().await;
    let (state, control) = backup_fixture(&f, "proj-stage");
    std::fs::write(control.join(".broker-deployment"), "a".repeat(40)).unwrap();
    let app = router_for_state(state);
    for (path, body) in [
        (
            "/backup/restore/verify",
            json!({"secret_key": format!("AGE-SECRET-KEY-1{}", "Q".repeat(58))}),
        ),
        ("/backup/restore/start", json!({})),
        ("/backup/capture", json!({"job_id": "a".repeat(32)})),
    ] {
        let (_, result) = post_json(&app, path, body).await;
        assert_eq!(result["ok"], false);
        assert!(result["message"].as_str().unwrap().contains("deployment"));
    }
    assert!(f.daemon.lock().unwrap().calls.is_empty());
}

#[tokio::test]
async fn backup_inventory_scopes_strictly_to_own_project_on_shared_host() {
    let f = Fixture::new().await;
    {
        let mut d = f.daemon.lock().unwrap();
        seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        // Second full production stack on the exact same Docker daemon!
        seed_stack(&mut d, "proj-prod", "production", "v1.34.1");
        d.helper_output = Some(json!({
            "ok": true,
            "datasets": [{"name": "backend-data", "bytes": 4096, "entries": 5}],
            "available_bytes": 50_000_000_000u64,
            "staging_device": 42,
        }));
    }
    let (state, _control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state);

    let (status, body) = get_json(&app, "/backup/inventory").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], true);
    assert_eq!(body["project"], "proj-stage");
    assert_eq!(body["environment"], "staging");
    assert_eq!(body["release"], "v1.35.0");
    assert_eq!(body["available_bytes"], 50_000_000_000u64);

    // Helper container MUST be networkless (`NetworkMode: "none"`), socketless, and only mount proj-stage volumes!
    let d = f.daemon.lock().unwrap();
    let create = d
        .calls
        .iter()
        .find(|(m, p, _)| m == "POST" && p == "/containers/create")
        .expect("helper container created");
    let host_cfg = &create.2["HostConfig"];
    assert_eq!(host_cfg["NetworkMode"], "none");
    let mounts = host_cfg["Mounts"].as_array().unwrap();
    assert!(
        mounts
            .iter()
            .all(|m| !m["Source"].as_str().unwrap_or("").contains("proj-prod"))
    );
    assert!(
        mounts
            .iter()
            .all(|m| !m["Target"].as_str().unwrap_or("").contains("docker.sock"))
    );
}

#[tokio::test]
async fn backup_capture_fences_broker_never_stops_self_and_releases_cleanly() {
    let f = Fixture::new().await;
    let stage_ids = {
        let mut d = f.daemon.lock().unwrap();
        let ids = seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        d.helper_outputs.push_back(
            json!({
                "ok": true,
                "manifest": {
                    "format": 2,
                    "id": "a".repeat(32),
                    "bytes": 1024,
                    "datasets": {"backend-data": {"sha256": "0".repeat(64), "bytes": 1024}},
                }
            })
            .to_string(),
        );
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
        ids
    };
    let (state, control) = backup_fixture(&f, "proj-stage");
    let job_id = "a".repeat(32);
    let _leases = lock_control_files(&control, &job_id);
    let app = router_for_state(state.clone());

    let (status, body) = post_json(
        &app,
        "/backup/capture",
        json!({"job_id": job_id, "guard_space": true}),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "capture body: {body}");
    assert_eq!(body["ok"], true, "capture body: {body}");
    assert!(state.maintenance_active());

    // While maintenance fence is held, agent run / worker restart / package install MUST reject with 503!
    let (s_agent, _) = post_json(&app, "/agent/run", json!({"prompt": "hi"})).await;
    assert_eq!(s_agent, StatusCode::SERVICE_UNAVAILABLE);
    let (s_worker, _) = post_json(&app, "/worker/restart", json!({})).await;
    assert_eq!(s_worker, StatusCode::SERVICE_UNAVAILABLE);
    let (s_pkg, _) = post_json(
        &app,
        "/packages/install",
        json!({"installation_id": "a".repeat(32), "source": "npm:foo"}),
    )
    .await;
    assert_eq!(s_pkg, StatusCode::SERVICE_UNAVAILABLE);

    // docker-broker and backend MUST NOT be stopped during live capture!
    {
        let d = f.daemon.lock().unwrap();
        let stopped_ids: BTreeSet<String> = d
            .calls
            .iter()
            .filter(|(m, p, _)| m == "POST" && p.ends_with("/stop"))
            .map(|(_, p, _)| {
                p.trim_start_matches("/containers/")
                    .trim_end_matches("/stop")
                    .to_owned()
            })
            .collect();
        assert!(!stopped_ids.contains(&stage_ids["docker-broker"]));
        assert!(!stopped_ids.contains(&stage_ids["backend"]));
        for svc in [
            "worker",
            "agentgateway",
            "workflow-mcp",
            "temporal",
            "maxio",
            "postgres",
        ] {
            assert!(
                stopped_ids.contains(&stage_ids[svc]),
                "expected {svc} to stop"
            );
        }
        let capture = d
            .calls
            .iter()
            .find(|(_, path, body)| path == "/containers/create" && body["Cmd"][0] == "capture")
            .expect("capture helper created");
        assert!(
            capture.2["Cmd"]
                .as_array()
                .unwrap()
                .contains(&json!("--guard-space"))
        );
        // pg_controldata helper MUST run read-only with CapDrop=ALL and CapAdd=[DAC_READ_SEARCH]
        let pg_create = d
            .calls
            .iter()
            .find(|(m, p, b)| {
                m == "POST"
                    && p == "/containers/create"
                    && b["Entrypoint"] == json!(["pg_controldata"])
            })
            .expect("pg_controldata helper created");
        assert_eq!(pg_create.2["HostConfig"]["ReadonlyRootfs"], true);
        assert_eq!(pg_create.2["HostConfig"]["CapDrop"], json!(["ALL"]));
        assert_eq!(
            pg_create.2["HostConfig"]["CapAdd"],
            json!(["DAC_READ_SEARCH"])
        );
    }

    // Release restarts all stopped services and lifts maintenance fence.
    let (status, body) = post_json(&app, "/backup/release", json!({})).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], true);
    assert!(!state.maintenance_active());
    {
        let d = f.daemon.lock().unwrap();
        for svc in [
            "postgres",
            "temporal",
            "maxio",
            "workflow-mcp",
            "agentgateway",
            "worker",
        ] {
            assert_eq!(d.containers[&stage_ids[svc]]["State"]["Status"], "running");
            assert_eq!(
                d.containers[&stage_ids[svc]]["HostConfig"]["RestartPolicy"]["Name"],
                "unless-stopped"
            );
        }
    }
}

#[tokio::test]
async fn backup_capture_recovers_all_services_if_partial_stop_fails() {
    let f = Fixture::new().await;
    let stage_ids = {
        let mut d = f.daemon.lock().unwrap();
        let ids = seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        // Fail stopping postgres partway through stop sequence!
        let pg_stop = format!("/containers/{}/stop", ids["postgres"]);
        d.fail.push(("POST".into(), pg_stop, 500, 1));
        ids
    };
    let (state, control) = backup_fixture(&f, "proj-stage");
    let job_id = "b".repeat(32);
    let _leases = lock_control_files(&control, &job_id);
    let app = router_for_state(state.clone());

    let (status, body) = post_json(&app, "/backup/capture", json!({"job_id": job_id})).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], false);
    assert!(!state.maintenance_active());

    // Every single service stopped before postgres MUST be restarted with restart policy restored!
    let d = f.daemon.lock().unwrap();
    for svc in [
        "worker",
        "agentgateway",
        "workflow-mcp",
        "temporal",
        "maxio",
        "postgres",
    ] {
        assert_eq!(
            d.containers[&stage_ids[svc]]["State"]["Status"], "running",
            "{svc} was left stopped after partial stop failure"
        );
        assert_eq!(
            d.containers[&stage_ids[svc]]["HostConfig"]["RestartPolicy"]["Name"], "unless-stopped",
            "{svc} restart policy was not restored"
        );
    }
}

#[tokio::test]
async fn restore_verify_delivers_secret_key_only_via_ephemeral_tmpfs_archive_not_env_or_cmd() {
    let f = Fixture::new().await;
    let backup_id = "c".repeat(32);
    {
        let mut d = f.daemon.lock().unwrap();
        seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        // 1. verify-restore helper stdout
        d.helper_outputs.push_back(
            json!({
                "ok": true,
                "snapshot_rel": format!("snapshots/prepared-tok/{backup_id}"),
                "staging_free_bytes": 40_000_000_000u64,
                "manifest": {
                    "format": 2,
                    "id": backup_id,
                    "app": "proj-stage",
                    "environment": "staging",
                    "release": "v1.35.0",
                    "created_at": "2026-04-15T03:00:00+00:00",
                    "bytes": 2048,
                    "datasets": {"backend-data": {"sha256": "0".repeat(64), "bytes": 2048}},
                    "postgres": {"kind": "physical", "major": "17", "image_id": format!("sha256:{}", "1".repeat(64)), "sealed": true},
                },
            })
            .to_string(),
        );
        // 2. pg_controldata --version
        d.helper_outputs
            .push_back("pg_controldata (PostgreSQL) 17.4\n".into());
        // 3. pg_controldata shutdown check
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
    }
    let (state, _control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state);

    let secret_key = format!("AGE-SECRET-KEY-1{}", "Q".repeat(58));
    let (status, body) = post_json(
        &app,
        "/backup/restore/verify",
        json!({
            "archive_id": backup_id,
            "secret_key": secret_key,
            "async": false,
        }),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "verify body: {body}");
    assert_eq!(body["ok"], true, "verify body: {body}");
    assert_eq!(body["restore_preview"]["id"], backup_id);
    assert_eq!(body["restore_preview"]["postgres_major"], "17");
    assert_eq!(body["restore_preview"]["safety_snapshot_fits"], true);

    // Ensure the secret key NEVER appeared in container Cmd or Env, only in the
    // root-only `/tmp/helper-in` archive upload (never shadowed by a Tmpfs mount)!
    let d = f.daemon.lock().unwrap();
    let create = d
        .calls
        .iter()
        .find(|(m, p, b)| {
            m == "POST"
                && p == "/containers/create"
                && b["Cmd"]
                    .as_array()
                    .is_some_and(|a| a.first().and_then(Value::as_str) == Some("verify-restore"))
        })
        .expect("verify-restore helper created");
    let create_str = create.2.to_string();
    assert!(!create_str.contains(&secret_key));
    assert_eq!(create.2["HostConfig"]["NetworkMode"], "none");
    assert!(create.2["HostConfig"].get("Tmpfs").is_none());
    assert!(!d.archives.is_empty());
    let mut entries = tar::Archive::new(d.archives[0].as_slice());
    let paths: Vec<String> = entries
        .entries()
        .unwrap()
        .map(|e| e.unwrap().path().unwrap().to_string_lossy().into_owned())
        .collect();
    assert_eq!(paths, vec!["helper-in", "helper-in/age.key"]);
}

#[tokio::test]
async fn backup_capture_rejects_foreign_writer_mounting_stack_volume() {
    let f = Fixture::new().await;
    {
        let mut d = f.daemon.lock().unwrap();
        seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        // Foreign running container mounting proj-stage's backend-data volume!
        let rogue_id = next_id(&mut d);
        d.containers.insert(
            rogue_id.clone(),
            json!({
                "Id": rogue_id,
                "Name": "/rogue-writer",
                "Image": format!("sha256:{}", "2".repeat(64)),
                "Config": {"Labels": {}},
                "HostConfig": {"RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}},
                "Mounts": [{"Type": "volume", "Name": "proj-stage-backend-data", "Destination": "/mnt", "RW": true}],
                "State": {"Status": "running", "Running": true, "Paused": false},
                "Created": 1,
            }),
        );
    }
    let (state, _control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state);

    let (status, body) = get_json(&app, "/backup/inventory").await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["ok"], false);
    assert!(
        body["message"]
            .as_str()
            .unwrap_or("")
            .contains("rogue-writer")
    );
}

#[tokio::test]
async fn restore_start_stops_backend_first_with_double_sigterm_never_stops_broker_and_completes() {
    let f = Fixture::new().await;
    let backup_id = "d".repeat(32);
    let stage_ids = {
        let mut d = f.daemon.lock().unwrap();
        let ids = seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        // 1. verify-restore helper
        d.helper_outputs.push_back(
            json!({
                "ok": true,
                "snapshot_rel": format!("snapshots/prepared-tok/{backup_id}"),
                "staging_free_bytes": 40_000_000_000u64,
                "manifest": {
                    "format": 2,
                    "id": backup_id,
                    "app": "proj-stage",
                    "environment": "staging",
                    "release": "v1.35.0",
                    "created_at": "2026-04-15T03:00:00+00:00",
                    "bytes": 2048,
                    "dynamic": {},
                    "datasets": {"backend-data": {"sha256": "0".repeat(64), "bytes": 2048}},
                    "postgres": {"kind": "physical", "major": "17", "image_id": format!("sha256:{}", "1".repeat(64)), "sealed": true},
                },
            })
            .to_string(),
        );
        // 2. pg_controldata --version
        d.helper_outputs
            .push_back("pg_controldata (PostgreSQL) 17.4\n".into());
        // 3. pg_controldata shutdown check
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
        // 4. staging-check before start_restore from verify_token
        d.helper_outputs.push_back(
            json!({"ok": true, "exists": true, "staging_free_bytes": 40_000_000_000u64})
                .to_string(),
        );
        // 5. pg_controldata --version (preflight)
        d.helper_outputs
            .push_back("pg_controldata (PostgreSQL) 17.4\n".into());
        // 6. pg_controldata shutdown check (preflight)
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
        // 7. pre-restore safety capture helper
        d.helper_outputs
            .push_back(json!({"ok": true, "manifest": {"id": "e".repeat(32)}}).to_string());
        // 8. apply helper
        d.helper_outputs.push_back(
            json!({"ok": true, "restored": ["backend-data"], "bytes": 2048}).to_string(),
        );
        // 9. final discard helper
        d.helper_outputs
            .push_back(json!({"ok": true, "removed": []}).to_string());
        ids
    };
    let (state, control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state.clone());

    let secret_key = format!("AGE-SECRET-KEY-1{}", "Q".repeat(58));
    let (_, verify_body) = post_json(
        &app,
        "/backup/restore/verify",
        json!({"archive_id": backup_id, "secret_key": secret_key, "async": false}),
    )
    .await;
    assert_eq!(verify_body["ok"], true);
    let token = verify_body["restore_preview"]["verify_token"]
        .as_str()
        .unwrap()
        .to_owned();

    let (_, start_body) = post_json(
        &app,
        "/backup/restore/start",
        json!({"verify_token": token, "pause_schedules": true, "skip_safety_snapshot": false}),
    )
    .await;
    assert_eq!(start_body["ok"], true, "start body: {start_body}");
    assert_eq!(start_body["restore"]["status"], "applying");

    let mut final_status = Value::Null;
    for _ in 0..80 {
        let (_, st) = get_json(&app, "/backup/status").await;
        if st["restore"]["status"] == "completed" || st["restore"]["status"] == "failed" {
            final_status = st["restore"].clone();
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(
        final_status["status"], "completed",
        "restore final status: {final_status}"
    );
    assert!(!state.maintenance_active());
    assert!(control.join("post-restore-pause-schedules").is_file());
    assert_eq!(std::fs::read(control.join("phase")).unwrap(), b"open");

    let d = f.daemon.lock().unwrap();
    let backend_id = &stage_ids["backend"];
    let broker_id = &stage_ids["docker-broker"];
    let kill_idx = d
        .calls
        .iter()
        .position(|(m, p, _)| m == "POST" && p == &format!("/containers/{backend_id}/kill"))
        .expect("backend SIGTERM expedite signal sent");
    let first_other_stop = d
        .calls
        .iter()
        .position(|(m, p, _)| {
            m == "POST" && p.ends_with("/stop") && p != &format!("/containers/{backend_id}/stop")
        })
        .expect("other service stopped");
    assert!(kill_idx < first_other_stop);
    assert!(
        !d.calls
            .iter()
            .any(|(m, p, _)| m == "POST" && p == &format!("/containers/{broker_id}/stop"))
    );
    let helper_create = d
        .calls
        .iter()
        .position(|(_, p, body)| {
            p == "/containers/create"
                && body["Cmd"][0]
                    .as_str()
                    .is_some_and(|cmd| cmd.contains("postgres --single"))
        })
        .expect("credential helper created");
    let (_, _, helper) = &d.calls[helper_create];
    assert_eq!(helper["HostConfig"]["NetworkMode"], "none");
    assert_eq!(helper["HostConfig"]["LogConfig"]["Type"], "none");
    assert_eq!(helper["HostConfig"]["Mounts"].as_array().unwrap().len(), 1);
    assert_eq!(
        helper["HostConfig"]["Mounts"][0]["Source"],
        "proj-stage-postgres-data"
    );
    let index = |action: &str, id: &str| {
        d.calls
            .iter()
            .position(|(_, p, _)| p == &format!("/containers/{id}/{action}"))
            .unwrap()
    };
    assert!(index("stop", &stage_ids["postgres"]) < helper_create);
    let apply = d
        .calls
        .iter()
        .position(|(_, p, body)| p == "/containers/create" && body["Cmd"][0] == "apply")
        .unwrap();
    assert!(apply < helper_create);
    let wait = d.calls[helper_create..]
        .iter()
        .position(|(_, p, _)| p.ends_with("/wait"))
        .unwrap()
        + helper_create;
    assert!(wait < index("start", &stage_ids["postgres"]));
    assert!(index("start", &stage_ids["postgres"]) < index("start", &stage_ids["temporal"]));
    let sql_archive = d.archives.last().unwrap();
    let mut archive = tar::Archive::new(sql_archive.as_slice());
    let mut sql_file = archive.entries().unwrap().nth(1).unwrap().unwrap();
    assert_eq!(
        sql_file.path().unwrap().as_ref(),
        Path::new("helper-in/restore.sql")
    );
    assert_eq!(sql_file.header().mode().unwrap(), 0o600);
    let mut sql = String::new();
    std::io::Read::read_to_string(&mut sql_file, &mut sql).unwrap();
    assert!(sql.contains(&hex::encode(DESTINATION_PASSWORD)));
    assert!(!d.calls.iter().any(|(_, _, body)| {
        body.to_string()
            .contains(&hex::encode(DESTINATION_PASSWORD))
    }));
    for svc in [
        "postgres",
        "temporal",
        "maxio",
        "workflow-mcp",
        "agentgateway",
        "worker",
        "backend",
    ] {
        assert_eq!(d.containers[&stage_ids[svc]]["State"]["Status"], "running");
        assert_eq!(
            d.containers[&stage_ids[svc]]["HostConfig"]["RestartPolicy"]["Name"],
            "unless-stopped"
        );
    }
}

#[tokio::test]
async fn restore_automatically_rolls_back_to_safety_snapshot_when_apply_fails() {
    assert_restore_rollback(false, false, false).await;
}

#[tokio::test]
async fn restore_automatically_rolls_back_when_the_postgres_login_role_cannot_be_updated() {
    assert_restore_rollback(true, false, false).await;
}

#[tokio::test]
async fn an_unrecoverable_apply_keeps_the_journal_and_writers_offline() {
    assert_restore_rollback(false, true, false).await;
    assert_restore_rollback(false, false, true).await;
}

async fn assert_restore_rollback(
    fail_reconciliation: bool,
    fail_rollback: bool,
    skip_safety: bool,
) {
    let f = Fixture::new().await;
    let backup_id = "f".repeat(32);
    {
        let mut d = f.daemon.lock().unwrap();
        seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        d.helper_outputs.push_back(
            json!({
                "ok": true,
                "snapshot_rel": format!("snapshots/prepared-tok/{backup_id}"),
                "staging_free_bytes": 40_000_000_000u64,
                "manifest": {
                    "format": 2,
                    "id": backup_id,
                    "app": "proj-stage",
                    "environment": "staging",
                    "release": "v1.35.0",
                    "created_at": "2026-04-15T03:00:00+00:00",
                    "bytes": 2048,
                    "dynamic": {},
                    "datasets": {"backend-data": {"sha256": "0".repeat(64), "bytes": 2048}},
                    "postgres": {"kind": "physical", "major": "17", "image_id": format!("sha256:{}", "1".repeat(64)), "sealed": true},
                },
            })
            .to_string(),
        );
        d.helper_outputs
            .push_back("pg_controldata (PostgreSQL) 17.4\n".into());
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
        d.helper_outputs.push_back(
            json!({"ok": true, "exists": true, "staging_free_bytes": 40_000_000_000u64})
                .to_string(),
        );
        d.helper_outputs
            .push_back("pg_controldata (PostgreSQL) 17.4\n".into());
        d.helper_outputs
            .push_back("Database cluster state:               shut down\n".into());
        if !skip_safety {
            d.helper_outputs
                .push_back(json!({"ok": true, "manifest": {"id": "e".repeat(32)}}).to_string());
        }
        if fail_reconciliation {
            d.helper_outputs.push_back(json!({"ok": true}).to_string());
            d.helper_exits.extend([0, 0, 0, 0, 0, 0, 0, 0, 1]);
        } else {
            d.helper_outputs.push_back(
                json!({"ok": false, "error": "checksum mismatch on workflows"}).to_string(),
            );
        }
        d.helper_outputs.push_back(
            json!({"ok": !fail_rollback, "restored": ["backend-data"], "bytes": 2048}).to_string(),
        );
        d.helper_outputs
            .push_back(json!({"ok": true, "removed": []}).to_string());
    }
    let (state, control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state.clone());

    let secret_key = format!("AGE-SECRET-KEY-1{}", "Q".repeat(58));
    let (_, verify_body) = post_json(
        &app,
        "/backup/restore/verify",
        json!({"archive_id": backup_id, "secret_key": secret_key, "async": false}),
    )
    .await;
    let token = verify_body["restore_preview"]["verify_token"]
        .as_str()
        .unwrap()
        .to_owned();
    let (_, start_body) = post_json(
        &app,
        "/backup/restore/start",
        json!({"verify_token": token, "pause_schedules": true, "skip_safety_snapshot": skip_safety}),
    )
    .await;
    assert_eq!(start_body["ok"], true);

    let mut final_status = Value::Null;
    for _ in 0..80 {
        let (_, st) = get_json(&app, "/backup/status").await;
        if st["restore"]["status"] == "completed" || st["restore"]["status"] == "failed" {
            final_status = st["restore"].clone();
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(final_status["status"], "failed");
    if fail_rollback || skip_safety {
        assert_eq!(final_status["stage"], "recovery_required", "{final_status}");
        let journal: Value = serde_json::from_slice(
            &std::fs::read(control.join(".broker-live-capture.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(journal["phase"], "applying");
        assert_eq!(journal["safety_snapshot"].is_string(), !skip_safety);
        assert!(control.join(".broker-prepared-restore.json").exists());
        assert_eq!(std::fs::read(control.join("phase")).unwrap(), b"read-only");
        assert!(state.maintenance_active());
        assert!(
            !f.daemon
                .lock()
                .unwrap()
                .calls
                .iter()
                .any(|(method, path, _)| method == "POST"
                    && path.ends_with("/start")
                    && journal["services"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .any(|svc| path
                            == &format!("/containers/{}/start", svc["id"].as_str().unwrap())))
        );
        return;
    }
    assert_eq!(final_status["stage"], "rolled_back", "{final_status}");
    if fail_reconciliation {
        assert!(
            final_status["error"]
                .as_str()
                .unwrap()
                .contains("Could not reconcile restored PostgreSQL credentials")
        );
    }
    assert!(
        final_status["error"]
            .as_str()
            .unwrap_or("")
            .contains("safely rolled back")
    );
    assert!(!state.maintenance_active());
}

#[tokio::test]
async fn backup_status_exposes_live_helper_progress_from_stderr_frames() {
    let f = Fixture::new().await;
    let job_id = "e".repeat(32);
    let gate = Arc::new(tokio::sync::Barrier::new(2));
    {
        let mut d = f.daemon.lock().unwrap();
        seed_stack(&mut d, "proj-stage", "staging", "v1.35.0");
        d.wait_gate = Some(gate.clone());
        d.helper_stderr_lines.push(
            json!({
                "progress": true,
                "stage": "encrypting",
                "detail": "Compressing & encrypting archive…",
                "bytes_done": 536_870_912u64,
                "bytes_total": 2_147_483_648u64,
            })
            .to_string(),
        );
        d.helper_outputs.push_back(
            json!({
                "ok": true,
                "published_direct": true,
                "size": 900_000_000u64,
                "sha256": "0".repeat(64),
                "release": "v1.35.0",
                "created_at": "2026-04-15T03:00:00+00:00",
                "dataset_bytes": 2_147_483_648u64,
                "dataset_count": 8,
            })
            .to_string(),
        );
    }
    let (state, _control) = backup_fixture(&f, "proj-stage");
    let app = router_for_state(state);

    let app_for_pkg = app.clone();
    let jid = job_id.clone();
    let pkg_task = tokio::spawn(async move {
        post_json(
            &app_for_pkg,
            "/backup/package",
            json!({"job_id": jid, "recipient": format!("age1{}", "q".repeat(58)), "guard_space": true}),
        )
        .await
    });

    // Wait until the stderr follower has updated in-memory progress while /wait is gated.
    let mut observed = Value::Null;
    for _ in 0..50 {
        let (_, st) = get_json(&app, "/backup/status").await;
        if st["progress"]["bytes_done"].as_u64() == Some(536_870_912u64) {
            observed = st["progress"].clone();
            break;
        }
        tokio::time::sleep(Duration::from_millis(30)).await;
    }
    assert_eq!(observed["operation"], "package");
    assert_eq!(observed["job_id"], job_id);
    assert_eq!(observed["stage"], "encrypting");
    assert_eq!(observed["bytes_done"], 536_870_912u64);
    assert_eq!(observed["bytes_total"], 2_147_483_648u64);

    // Release the helper wait barrier and confirm progress clears after completion.
    gate.wait().await;
    let (status, pkg_body) = pkg_task.await.unwrap();
    assert_eq!(status, StatusCode::OK);
    assert_eq!(pkg_body["ok"], true);
    {
        let d = f.daemon.lock().unwrap();
        let package = d
            .calls
            .iter()
            .find(|(_, path, body)| path == "/containers/create" && body["Cmd"][0] == "package")
            .expect("package helper created");
        assert!(
            package.2["Cmd"]
                .as_array()
                .unwrap()
                .contains(&json!("--guard-space"))
        );
    }
    let (_, after) = get_json(&app, "/backup/status").await;
    assert!(after["progress"].is_null());
}
