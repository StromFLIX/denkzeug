from pathlib import Path

import pytest
import yaml

from scripts import verify_private_staging as verifier

SHA = "a" * 40


@pytest.fixture
def staging(monkeypatch):
    monkeypatch.delenv("EXPECTED_STAGING_UUID", raising=False)
    for key, value in {
        "EXPECTED_SHA": SHA,
        "REQUEST_STAGING_UUID": "private-staging",
        "REQUEST_DEPLOYMENT_UUID": "deployment-1",
        "APP_URL": "https://staging.example.test",
    }.items():
        monkeypatch.setenv(key, value)
    health = {
        "environment": "staging",
        "build_commit": SHA,
        "status": "ok",
        "chat_draining": False,
        "release_tag": None,
    }
    checked = []

    def request(url, token, *, internal):
        assert url == "https://staging.example.test/healthz"
        assert not token
        assert internal
        return health

    monkeypatch.setattr(verifier.release, "request", request)
    monkeypatch.setattr(verifier.release, "healthy", checked.append)
    return health, checked


def test_verifies_revision_before_checking_authenticated_readiness(staging):
    _, checked = staging
    verifier.verify()
    assert checked == ["staging"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("build_commit", "b" * 40),
        ("environment", "production"),
        ("chat_draining", True),
        ("status", "down"),
        ("release_tag", "v1.44.0"),
    ],
)
def test_rejects_wrong_or_unready_build_before_sending_token(staging, field, value):
    health, checked = staging
    health[field] = value
    with pytest.raises(RuntimeError, match="expected ready staging build"):
        verifier.verify()
    assert not checked


@pytest.mark.parametrize("key", ["REQUEST_STAGING_UUID", "REQUEST_DEPLOYMENT_UUID"])
def test_rejects_invalid_dispatch_ids_before_checking_readiness(staging, monkeypatch, key):
    _, checked = staging
    monkeypatch.setenv(key, "not/an/identifier")
    with pytest.raises(ValueError, match="Invalid Coolify resource identifier"):
        verifier.verify()
    assert not checked


def test_private_workflow_uses_legacy_smokes_without_coolify_access():
    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    legacy = yaml.safe_load((workflows / "deploy.yml").read_text())["jobs"]["deploy"]
    path = workflows / "verify-private-staging.yml"
    workflow = yaml.safe_load(path.read_text())
    verify = workflow["jobs"]["verify-private-staging"]

    def smoke_commands(job):
        return [step["run"] for step in job["steps"] if "scripts.check_" in step.get("run", "")]

    # PyYAML's YAML 1.1 resolver treats `on` as a boolean.
    dispatch = workflow[True]
    assert set(dispatch) == {"workflow_dispatch"}
    assert set(dispatch["workflow_dispatch"]["inputs"]) == {"expected_sha", "app_uuid", "deployment_uuid"}
    assert workflow["run-name"] == (
        "Private staging ${{ inputs.expected_sha }} ${{ inputs.app_uuid }} ${{ inputs.deployment_uuid }}"
    )
    assert verify["env"]["APP_URL"] == "${{ vars.APP_URL }}"
    assert "PULLUP_STAGING_UUID" not in path.read_text()
    assert workflow["permissions"] == {"contents": "read"}
    assert verify["runs-on"] == "ubuntu-latest"
    assert smoke_commands(verify) == smoke_commands(legacy)
    assert verify["if"] == "github.ref == 'refs/heads/main'"
    assert verify["environment"] == "pullup-staging-smoke"
    assert verify["steps"][1]["run"] == "python3 -m scripts.verify_private_staging --wait"
    assert verify["steps"][-1]["run"] == "python3 -m scripts.verify_private_staging"
    assert "COOLIFY_TOKEN" not in path.read_text()
    assert "COOLIFY_URL" not in path.read_text()
