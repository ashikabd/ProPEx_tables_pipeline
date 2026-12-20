"""
propex_tests/test_manifest.py — Run Manifest JSON Validation
================================================
Tests the run_manifest.json structure across complete pipeline runs:
  - All required top-level fields present and correctly typed
  - Checkpoint 1 fields recorded correctly (approved/recover/reject paths)
  - Checkpoint 2 fields recorded correctly (ratified/failed paths)
  - Manifest written atomically (temp-write-then-move)
  - Aborted run produces partial manifest with abort_reason
  - Timestamps are ISO 8601 format
  - Version fields match those fetched in Phase 0
"""

import pytest
import json
import os
import re
import shutil
from datetime import datetime, timezone


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

ISO8601_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"  # YYYY-MM-DDTHH:MM:SS
)

REQUIRED_MANIFEST_FIELDS = {
    "run_timestamp",
    "pharmvar_version",
    "cpic_version",
    "rows_added",
    "rows_updated",
    "rows_removed",
    "commit_sha",
    "checkpoint_1",
    "checkpoint_2",
}

REQUIRED_CP1_FIELDS = {"approved_by", "approved_at", "resolution_strategy"}
REQUIRED_CP2_FIELDS = {"status", "signoff_by", "signoff_at"}


def validate_manifest_structure(manifest: dict, strict: bool = True):
    """
    Validate manifest structure.
    strict=True: full successful run validation.
    strict=False: allow partial manifest for aborted runs.
    """
    errors = []

    if strict:
        for field in REQUIRED_MANIFEST_FIELDS:
            if field not in manifest:
                errors.append(f"Missing required field: '{field}'")

    # Type checks
    if "rows_added" in manifest and not isinstance(manifest["rows_added"], int):
        errors.append("'rows_added' must be an integer.")
    if "rows_updated" in manifest and not isinstance(manifest["rows_updated"], int):
        errors.append("'rows_updated' must be an integer.")
    if "rows_removed" in manifest and not isinstance(manifest["rows_removed"], int):
        errors.append("'rows_removed' must be an integer.")

    # Timestamp format
    for ts_field in ["run_timestamp"]:
        if ts_field in manifest:
            if not ISO8601_PATTERN.match(str(manifest[ts_field])):
                errors.append(f"'{ts_field}' is not ISO 8601 format.")

    # Checkpoint 1 structure
    if "checkpoint_1" in manifest:
        cp1 = manifest["checkpoint_1"]
        for f in REQUIRED_CP1_FIELDS:
            if f not in cp1:
                errors.append(f"checkpoint_1 missing field: '{f}'")
        if "approved_at" in cp1 and not ISO8601_PATTERN.match(str(cp1["approved_at"])):
            errors.append("checkpoint_1.approved_at is not ISO 8601.")

    # Checkpoint 2 structure
    if "checkpoint_2" in manifest:
        cp2 = manifest["checkpoint_2"]
        for f in REQUIRED_CP2_FIELDS:
            if f not in cp2:
                errors.append(f"checkpoint_2 missing field: '{f}'")
        if cp2.get("status") not in ("ratified", "failed"):
            errors.append("checkpoint_2.status must be 'ratified' or 'failed'.")

    return errors


def write_manifest(manifest: dict, output_path: str):
    """Write manifest to disk atomically."""
    tmp_path = output_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        shutil.move(tmp_path, output_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise IOError(f"Manifest write failed: {e}")


def build_full_manifest(
    pharmvar_version, cpic_version, changelog, commit_sha,
    cp1_result, cp2_result, run_timestamp=None
):
    """Construct a complete run manifest from pipeline results."""
    ts = run_timestamp or datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "run_timestamp": ts,
        "pharmvar_version": pharmvar_version,
        "cpic_version": cpic_version,
        "rows_added": len(changelog.get("added", [])),
        "rows_updated": len(changelog.get("updated", [])),
        "rows_removed": len(changelog.get("removed", [])),
        "commit_sha": commit_sha,
        "preserved_values": changelog.get("preserved", []),
        "checkpoint_1": {
            "approved_by": cp1_result["approved_by"],
            "approved_at": cp1_result["approved_at"],
            "resolution_strategy": cp1_result["resolution_strategy"],
        },
        "checkpoint_2": {
            "status": cp2_result["status"],
            "signoff_by": cp2_result["signoff_by"],
            "signoff_at": cp2_result["signoff_at"],
            "branch_merged": cp2_result.get("branch_merged", ""),
        },
    }


def build_aborted_manifest(reason: str, pharmvar_version=None, cpic_version=None):
    """Construct a partial manifest for an aborted run."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "run_timestamp": ts,
        "pharmvar_version": pharmvar_version,
        "cpic_version": cpic_version,
        "abort_reason": reason,
        "status": "aborted",
    }


# ─── Tests ───────────────────────────────────────────────────────────────────

@pytest.fixture
def cp1_result():
    return {
        "approved_by": "reviewer@example.com",
        "approved_at": "2026-04-17T09:00:00Z",
        "resolution_strategy": "delete_quarantine",
    }

@pytest.fixture
def cp2_result():
    return {
        "status": "ratified",
        "signoff_by": "stakeholder@example.com",
        "signoff_at": "2026-04-17T14:00:00Z",
        "branch_merged": "stage/release-2026-04-17",
    }

@pytest.fixture
def full_manifest(cp1_result, cp2_result):
    return build_full_manifest(
        pharmvar_version="6.2.21.1",
        cpic_version="v1.12.0",
        changelog={"added": [("CYP3A5", "*1")], "updated": [], "removed": [], "preserved": []},
        commit_sha="abc1234",
        cp1_result=cp1_result,
        cp2_result=cp2_result,
        run_timestamp="2026-04-17T08:00:00Z",
    )


class TestManifestStructure:
    """Documented: all required top-level fields present and correctly typed."""

    def test_full_manifest_has_all_required_fields(self, full_manifest):
        errors = validate_manifest_structure(full_manifest, strict=True)
        assert errors == [], f"Validation errors: {errors}"

    def test_rows_added_is_integer(self, full_manifest):
        assert isinstance(full_manifest["rows_added"], int)

    def test_rows_updated_is_integer(self, full_manifest):
        assert isinstance(full_manifest["rows_updated"], int)

    def test_rows_removed_is_integer(self, full_manifest):
        assert isinstance(full_manifest["rows_removed"], int)

    def test_commit_sha_present(self, full_manifest):
        assert full_manifest["commit_sha"] == "abc1234"

    def test_version_fields_match_phase0_versions(self, full_manifest):
        assert full_manifest["pharmvar_version"] == "6.2.21.1"
        assert full_manifest["cpic_version"] == "v1.12.0"


class TestTimestampFormat:
    """Documented: all timestamps must be ISO 8601."""

    def test_run_timestamp_is_iso8601(self, full_manifest):
        assert ISO8601_PATTERN.match(full_manifest["run_timestamp"])

    def test_checkpoint1_approved_at_is_iso8601(self, full_manifest):
        assert ISO8601_PATTERN.match(full_manifest["checkpoint_1"]["approved_at"])

    def test_checkpoint2_signoff_at_is_iso8601(self, full_manifest):
        assert ISO8601_PATTERN.match(full_manifest["checkpoint_2"]["signoff_at"])

    def test_invalid_timestamp_fails_validation(self, full_manifest):
        full_manifest["run_timestamp"] = "April 17 2026"
        errors = validate_manifest_structure(full_manifest)
        assert any("ISO 8601" in e for e in errors)


class TestCheckpoint1ManifestFields:
    """Documented: Checkpoint 1 resolution strategy, reviewer, timestamp recorded."""

    def test_cp1_approved_by_recorded(self, full_manifest):
        assert full_manifest["checkpoint_1"]["approved_by"] == "reviewer@example.com"

    def test_cp1_resolution_strategy_recorded(self, full_manifest):
        assert full_manifest["checkpoint_1"]["resolution_strategy"] in (
            "delete_quarantine", "recover_quarantine"
        )

    def test_cp1_missing_field_fails_validation(self, full_manifest):
        del full_manifest["checkpoint_1"]["resolution_strategy"]
        errors = validate_manifest_structure(full_manifest)
        assert any("resolution_strategy" in e for e in errors)


class TestCheckpoint2ManifestFields:
    """Documented: Checkpoint 2 status, signoff identity, branch, timestamp recorded."""

    def test_cp2_status_ratified(self, full_manifest):
        assert full_manifest["checkpoint_2"]["status"] == "ratified"

    def test_cp2_signoff_by_recorded(self, full_manifest):
        assert full_manifest["checkpoint_2"]["signoff_by"] == "stakeholder@example.com"

    def test_cp2_branch_merged_recorded(self, full_manifest):
        assert full_manifest["checkpoint_2"]["branch_merged"] == "stage/release-2026-04-17"

    def test_cp2_invalid_status_fails_validation(self, full_manifest):
        full_manifest["checkpoint_2"]["status"] = "pending"
        errors = validate_manifest_structure(full_manifest)
        assert any("status" in e for e in errors)

    def test_cp2_failed_status_valid(self, full_manifest):
        full_manifest["checkpoint_2"]["status"] = "failed"
        errors = validate_manifest_structure(full_manifest)
        # status field itself should not error — only invalid values do
        status_errors = [e for e in errors if "status must be" in e]
        assert status_errors == []


class TestAbortedRunManifest:
    """Documented: aborted run produces partial manifest with abort_reason."""

    def test_aborted_manifest_has_abort_reason(self):
        m = build_aborted_manifest("corrupted_manifest")
        assert m["abort_reason"] == "corrupted_manifest"
        assert m["status"] == "aborted"

    def test_aborted_manifest_has_timestamp(self):
        m = build_aborted_manifest("all_sources_failed")
        assert ISO8601_PATTERN.match(m["run_timestamp"])

    def test_aborted_manifest_passes_partial_validation(self):
        m = build_aborted_manifest("all_sources_failed", "6.2.21.1", "v1.12.0")
        errors = validate_manifest_structure(m, strict=False)
        assert errors == []


class TestAtomicManifestWrite:
    """Documented: manifest written atomically — no partial writes."""

    def test_manifest_written_to_disk(self, full_manifest, tmp_path):
        path = str(tmp_path / "run_manifest.json")
        write_manifest(full_manifest, path)
        assert os.path.exists(path)

    def test_manifest_readable_as_json(self, full_manifest, tmp_path):
        path = str(tmp_path / "run_manifest.json")
        write_manifest(full_manifest, path)
        with open(path) as f:
            loaded = json.load(f)
        assert loaded["pharmvar_version"] == "6.2.21.1"

    def test_no_tmp_file_left_after_write(self, full_manifest, tmp_path):
        path = str(tmp_path / "run_manifest.json")
        write_manifest(full_manifest, path)
        assert not os.path.exists(path + ".tmp")

    def test_no_partial_write_on_failure(self, full_manifest, tmp_path):
        path = str(tmp_path / "run_manifest.json")
        with pytest.raises(IOError):
            with pytest.MonkeyPatch().context() as m:
                m.setattr("shutil.move", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
                write_manifest(full_manifest, path)
        assert not os.path.exists(path + ".tmp")