"""
propex_tests/test_phase0.py — Phase 0: Version Detection
============================================
Tests the scheduler-triggered version check logic:
  - Normalizing version strings to 4-part tuples
  - Detecting new versions for CPIC and PharmVar independently
  - Partial update logic (one source updated, one uses last-known-good)
  - Manifest missing → full ingest
  - Manifest corrupted → immediate abort
  - API failure → retry 3× then fall back to last known version
  - All-sources API failure → abort
"""

import pytest
import json
from unittest.mock import patch, MagicMock


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

def normalize_version(version_str: str) -> tuple:
    """
    Normalize any version string to a 4-part numeric tuple.
    CPIC:     vMAJOR.MINOR.PATCH       → (MAJOR, MINOR, PATCH, 0)
    PharmVar: MAJOR.MINOR.PATCH.HOTFIX → (MAJOR, MINOR, PATCH, HOTFIX)
    """
    v = version_str.lstrip("v")
    parts = v.split(".")
    parts = [int(p) for p in parts]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def is_newer_version(new_ver: str, old_ver: str) -> bool:
    """Return True if new_ver is strictly newer than old_ver."""
    return normalize_version(new_ver) > normalize_version(old_ver)


def load_manifest(manifest_path: str) -> dict:
    """
    Load and validate the run manifest.
    Returns dict on success.
    Raises FileNotFoundError if missing.
    Raises ValueError if corrupted/invalid JSON.
    """
    try:
        with open(manifest_path, "r") as f:
            data = json.load(f)
        # Minimal structure check
        required = {"pharmvar_version", "cpic_version"}
        if not required.issubset(data.keys()):
            raise ValueError("Manifest missing required version fields.")
        return data
    except json.JSONDecodeError as e:
        raise ValueError(f"Manifest corrupted: {e}")


def fetch_with_retry(fetch_fn, max_retries: int = 3):
    """
    Call fetch_fn up to max_retries times.
    Returns (success: bool, result_or_error).
    """
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            result = fetch_fn()
            return True, result
        except Exception as e:
            last_error = e
    return False, last_error


def run_phase0(pharmvar_fetch_fn, cpic_fetch_fn, manifest_path: str):
    """
    Phase 0 entry point.
    Returns a dict describing what should happen next:
      - 'proceed': True/False
      - 'pharmvar_data': fetched or last-known
      - 'cpic_data': fetched or last-known
      - 'reason': abort reason if not proceeding
      - 'partial_fetch': True if only one source was live
    """
    # Load manifest
    manifest = None
    last_pharmvar = None
    last_cpic = None

    try:
        manifest = load_manifest(manifest_path)
        last_pharmvar = manifest.get("pharmvar_version")
        last_cpic = manifest.get("cpic_version")
    except FileNotFoundError:
        # No manifest → full ingest
        pass
    except ValueError:
        # Corrupted manifest → abort immediately
        return {"proceed": False, "reason": "corrupted_manifest"}

    # Fetch current versions
    pharmvar_ok, pharmvar_result = fetch_with_retry(pharmvar_fetch_fn)
    cpic_ok, cpic_result = fetch_with_retry(cpic_fetch_fn)

    # Both failed → abort
    if not pharmvar_ok and not cpic_ok:
        return {"proceed": False, "reason": "all_sources_failed"}

    # Resolve what data to use
    partial_fetch = False

    if pharmvar_ok:
        pharmvar_data = pharmvar_result
    else:
        # Fall back to last known
        pharmvar_data = {"version": last_pharmvar, "_source": "last_known"}
        partial_fetch = True

    if cpic_ok:
        cpic_data = cpic_result
    else:
        cpic_data = {"version": last_cpic, "_source": "last_known"}
        partial_fetch = True

    # Check if at least one source is new
    pharmvar_is_new = (last_pharmvar is None) or is_newer_version(pharmvar_data["version"], last_pharmvar)
    cpic_is_new = (last_cpic is None) or is_newer_version(cpic_data["version"], last_cpic)

    if not pharmvar_is_new and not cpic_is_new:
        return {"proceed": False, "reason": "no_new_versions"}

    return {
        "proceed": True,
        "pharmvar_data": pharmvar_data,
        "cpic_data": cpic_data,
        "partial_fetch": partial_fetch,
    }


# ─── Tests ───────────────────────────────────────────────────────────────────

class TestVersionNormalization:
    """Documented: versions are normalized to 4-part numeric tuples."""

    def test_cpic_standard_version_normalized(self):
        """CPIC vMAJOR.MINOR.PATCH padded to 4 parts."""
        assert normalize_version("v1.12.0") == (1, 12, 0, 0)

    def test_pharmvar_hotfix_version_normalized(self):
        """PharmVar hotfixes like 6.2.21.1 must not be ignored."""
        assert normalize_version("6.2.21.1") == (6, 2, 21, 1)

    def test_pharmvar_standard_version_padded(self):
        """PharmVar 3-part version gets .0 appended."""
        assert normalize_version("6.2.21") == (6, 2, 21, 0)

    def test_hotfix_is_newer_than_base(self):
        """6.2.21.1 must be detected as newer than 6.2.21.0."""
        assert is_newer_version("6.2.21.1", "6.2.21.0") is True

    def test_same_version_is_not_newer(self):
        assert is_newer_version("6.2.21.0", "6.2.21.0") is False

    def test_older_version_is_not_newer(self):
        assert is_newer_version("6.2.20.0", "6.2.21.0") is False

    def test_cpic_major_bump_detected(self):
        assert is_newer_version("v2.0.0", "v1.12.0") is True

    def test_cpic_minor_bump_detected(self):
        assert is_newer_version("v1.13.0", "v1.12.0") is True


class TestManifestHandling:
    """Documented: missing manifest → full ingest; corrupted → abort."""

    def test_valid_manifest_loads(self, valid_manifest):
        manifest = load_manifest(valid_manifest)
        assert manifest["pharmvar_version"] == "6.2.20.0"
        assert manifest["cpic_version"] == "v1.11.0"

    def test_missing_manifest_raises_file_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_manifest(str(tmp_path / "nonexistent.json"))

    def test_corrupted_manifest_raises_value_error(self, tmp_path):
        bad = tmp_path / "run_manifest.json"
        bad.write_text("{ this is not valid json }")
        with pytest.raises(ValueError, match="corrupted"):
            load_manifest(str(bad))

    def test_manifest_missing_version_fields_raises(self, tmp_path):
        incomplete = tmp_path / "run_manifest.json"
        incomplete.write_text(json.dumps({"run_timestamp": "2026-01-01"}))
        with pytest.raises(ValueError):
            load_manifest(str(incomplete))


class TestFetchRetry:
    """Documented: each source retries up to 3× on failure."""

    def test_succeeds_on_first_attempt(self):
        fn = MagicMock(return_value={"version": "6.2.21.1"})
        ok, result = fetch_with_retry(fn, max_retries=3)
        assert ok is True
        assert result["version"] == "6.2.21.1"
        assert fn.call_count == 1

    def test_succeeds_on_third_attempt(self):
        fn = MagicMock(side_effect=[Exception("timeout"), Exception("timeout"), {"version": "6.2.21.1"}])
        ok, result = fetch_with_retry(fn, max_retries=3)
        assert ok is True
        assert fn.call_count == 3

    def test_fails_after_three_attempts(self):
        fn = MagicMock(side_effect=Exception("API down"))
        ok, result = fetch_with_retry(fn, max_retries=3)
        assert ok is False
        assert fn.call_count == 3


class TestPhase0Logic:
    """Integration-level tests for Phase 0 decision logic."""

    def _make_pharmvar_fn(self, version="6.2.21.1"):
        return lambda: {"version": version}

    def _make_cpic_fn(self, version="v1.12.0"):
        return lambda: {"version": version}

    def _failing_fn(self):
        raise Exception("API unavailable")

    def test_both_sources_updated_proceeds(self, valid_manifest):
        result = run_phase0(
            self._make_pharmvar_fn("6.2.21.1"),
            self._make_cpic_fn("v1.12.0"),
            valid_manifest
        )
        assert result["proceed"] is True
        assert result["partial_fetch"] is False

    def test_only_pharmvar_updated_proceeds_partial(self, valid_manifest):
        """One source updated → partial update proceeds using last-known for the other."""
        result = run_phase0(
            self._make_pharmvar_fn("6.2.21.1"),  # newer
            self._make_cpic_fn("v1.11.0"),        # same as last known
            valid_manifest
        )
        assert result["proceed"] is True

    def test_no_new_versions_does_not_proceed(self, valid_manifest):
        """No changes in either source → pipeline should not run."""
        result = run_phase0(
            self._make_pharmvar_fn("6.2.20.0"),  # same as manifest
            self._make_cpic_fn("v1.11.0"),        # same as manifest
            valid_manifest
        )
        assert result["proceed"] is False
        assert result["reason"] == "no_new_versions"

    def test_one_api_fails_uses_last_known(self, valid_manifest):
        """PharmVar fails → uses last known version, proceeds if CPIC is new."""
        result = run_phase0(
            self._failing_fn,
            self._make_cpic_fn("v1.12.0"),  # newer
            valid_manifest
        )
        assert result["proceed"] is True
        assert result["partial_fetch"] is True
        assert result["pharmvar_data"]["_source"] == "last_known"

    def test_all_sources_fail_aborts(self, valid_manifest):
        """Both APIs down → pipeline must abort."""
        result = run_phase0(self._failing_fn, self._failing_fn, valid_manifest)
        assert result["proceed"] is False
        assert result["reason"] == "all_sources_failed"

    def test_missing_manifest_triggers_full_ingest(self, tmp_path):
        """No manifest file → treated as first run, full ingest."""
        result = run_phase0(
            self._make_pharmvar_fn("6.2.21.1"),
            self._make_cpic_fn("v1.12.0"),
            str(tmp_path / "nonexistent.json")
        )
        assert result["proceed"] is True

    def test_corrupted_manifest_aborts(self, tmp_path):
        """Corrupted manifest → immediate abort, no fetch attempted."""
        bad = tmp_path / "run_manifest.json"
        bad.write_text("{ CORRUPTED }")
        result = run_phase0(
            self._make_pharmvar_fn("6.2.21.1"),
            self._make_cpic_fn("v1.12.0"),
            str(bad)
        )
        assert result["proceed"] is False
        assert result["reason"] == "corrupted_manifest"