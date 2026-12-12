"""Tests for CI path-based job filtering."""

from __future__ import annotations

from scripts.ci_changes import ALL_IMAGES, classify


def test_backend_only_change_skips_heavy_unrelated_jobs():
    result = classify(["services/backend/nautionette_backend/api.py"])
    assert result["python"] is True
    assert result["frontend"] is False
    assert result["rust_broker"] is False
    assert result["speech"] is False
    assert result["temporal_upgrade"] is False
    assert result["agent_images"] is False
    assert result["compose"] is False
    assert [img["name"] for img in result["images"]] == ["backend"]


def test_frontend_only_change_skips_backend_and_temporal():
    result = classify(["services/frontend/src/App.vue"])
    assert result["frontend"] is True
    assert result["python"] is False
    assert result["temporal_upgrade"] is False
    assert result["agent_images"] is False
    assert [img["name"] for img in result["images"]] == ["frontend"]


def test_cli_source_change_rebuilds_the_self_hosted_backend_installer():
    result = classify(["services/cli/package-lock.json"])
    assert result["images"] == [{"name": "backend", "context": ".", "file": "services/backend/Dockerfile"}]


def test_temporal_change_triggers_upgrade_rehearsal_and_temporal_images():
    result = classify(["infra/temporal/Dockerfile"])
    assert result["temporal_upgrade"] is True
    names = {img["name"] for img in result["images"]}
    assert {
        "temporal",
        "temporal-tools",
        "temporal-legacy",
        "temporal-tools-legacy",
        "temporal-controller",
    } <= names


def test_agent_image_change_triggers_agent_images_job():
    result = classify(["images/pi-base/Dockerfile"])
    assert result["agent_images"] is True
    assert result["frontend"] is False
    assert result["temporal_upgrade"] is False


def test_force_full_or_missing_paths_runs_everything():
    for result in (classify(None), classify(["README.md"], force_full=True)):
        assert result["python"] is True
        assert result["rust_broker"] is True
        assert result["frontend"] is True
        assert result["speech"] is True
        assert result["temporal_upgrade"] is True
        assert result["agent_images"] is True
        assert result["compose"] is True
        assert result["images"] == ALL_IMAGES
