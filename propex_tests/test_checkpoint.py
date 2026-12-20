"""
propex_tests/test_checkpoint1.py — Checkpoint 1: Manual Review & Approval
=============================================================
Tests the holding-state logic between Phase 2 and Phase 3:
  - Categorized diff sent to reviewer (Additions, Updates, Quarantined Rows)
  - APPROVE keyword → proceed, quarantined rows deleted
  - RECOVER keyword → proceed, quarantined rows kept
  - REJECT keyword → pipeline aborts
  - 12-hour timeout → reminder notification sent
  - 24-hour timeout → pipeline enters SUSPENDED state (not aborted)
  - Manifest records resolution strategy, reviewer identity, timestamp
"""

import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

class CheckpointRejectedError(Exception):
    pass

class CheckpointSuspendedError(Exception):
    pass


def build_diff_summary(current: list, new_data: list) -> dict:
    """
    Compare current dataset to new data.
    Returns categorized diff: additions, updates, quarantined (rows in current but missing from new).
    """
    current_keys = {(r["gene"], r["star_allele"]): r for r in current}
    new_keys = {(r["gene"], r["star_allele"]): r for r in new_data}

    additions = [r for k, r in new_keys.items() if k not in current_keys]
    updates = [r for k, r in new_keys.items() if k in current_keys and r != current_keys[k]]
    quarantined = [r for k, r in current_keys.items() if k not in new_keys]

    return {
        "additions": additions,
        "updates": updates,
        "quarantined": quarantined,
    }


def process_checkpoint1_response(
    response_keyword: str,
    diff: dict,
    reviewer_email: str,
    responded_at: str,
    notify_fn=None,
    sent_at: datetime = None,
):
    """
    Process reviewer's keyword response for Checkpoint 1.
    Returns {'proceed': bool, 'resolution_strategy': str, 'quarantined_rows': list}
    """
    keyword = response_keyword.strip().upper()
    now = datetime.fromisoformat(responded_at)
    sent = sent_at or now

    elapsed_hours = (now - sent).total_seconds() / 3600

    if elapsed_hours >= 24:
        raise CheckpointSuspendedError("Checkpoint 1 timeout: pipeline entering SUSPENDED state.")

    if elapsed_hours >= 12 and notify_fn:
        notify_fn("reminder", reviewer_email)

    if keyword == "APPROVE":
        return {
            "proceed": True,
            "resolution_strategy": "delete_quarantine",
            "quarantined_rows": [],  # quarantined rows will be deleted
            "approved_by": reviewer_email,
            "approved_at": responded_at,
        }
    elif keyword == "RECOVER":
        return {
            "proceed": True,
            "resolution_strategy": "recover_quarantine",
            "quarantined_rows": diff["quarantined"],  # rows preserved
            "approved_by": reviewer_email,
            "approved_at": responded_at,
        }
    elif keyword == "REJECT":
        raise CheckpointRejectedError("Reviewer rejected the diff. Pipeline aborting.")
    else:
        raise ValueError(f"Unknown keyword: '{response_keyword}'. Expected APPROVE, RECOVER, or REJECT.")


def apply_checkpoint1_to_manifest(manifest: dict, checkpoint_result: dict) -> dict:
    """Update manifest with Checkpoint 1 resolution details."""
    manifest["checkpoint_1"] = {
        "approved_by": checkpoint_result["approved_by"],
        "approved_at": checkpoint_result["approved_at"],
        "resolution_strategy": checkpoint_result["resolution_strategy"],
        "email_message_id": checkpoint_result.get("email_message_id", ""),
    }
    return manifest


# ─── Tests ───────────────────────────────────────────────────────────────────

NOW = "2026-04-17T10:00:00"
REVIEWER = "reviewer@example.com"


class TestDiffCategorization:
    """Documented: email lists Additions, Updates, and Quarantined Rows."""

    def test_new_row_categorized_as_addition(self, current_dataset):
        new_data = current_dataset + [
            {"gene": "CYP3A5", "star_allele": "*1", "activity_score": "1.0", "function": "Normal Function",
             "phenotype": "Normal Metabolizer"}
        ]
        diff = build_diff_summary(current_dataset, new_data)
        assert len(diff["additions"]) == 1
        assert diff["additions"][0]["gene"] == "CYP3A5"

    def test_changed_row_categorized_as_update(self, current_dataset):
        updated = [r.copy() for r in current_dataset]
        updated[0]["activity_score"] = "0.5"  # change CYP2D6 *1
        diff = build_diff_summary(current_dataset, updated)
        assert len(diff["updates"]) == 1

    def test_missing_row_categorized_as_quarantined(self, current_dataset):
        new_data = [r for r in current_dataset if r["star_allele"] != "*4"]  # *4 removed from source
        diff = build_diff_summary(current_dataset, new_data)
        assert len(diff["quarantined"]) == 1
        assert diff["quarantined"][0]["star_allele"] == "*4"

    def test_no_changes_produces_empty_diff(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset)
        assert diff["additions"] == []
        assert diff["updates"] == []
        assert diff["quarantined"] == []


class TestApproveKeyword:
    """Documented: APPROVE → proceed, quarantined rows deleted."""

    def test_approve_proceeds(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset[:-1])  # last row quarantined
        result = process_checkpoint1_response("APPROVE", diff, REVIEWER, NOW)
        assert result["proceed"] is True

    def test_approve_deletes_quarantined_rows(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset[:-1])
        result = process_checkpoint1_response("APPROVE", diff, REVIEWER, NOW)
        assert result["quarantined_rows"] == []
        assert result["resolution_strategy"] == "delete_quarantine"

    def test_approve_case_insensitive(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset)
        result = process_checkpoint1_response("approve", diff, REVIEWER, NOW)
        assert result["proceed"] is True


class TestRecoverKeyword:
    """Documented: RECOVER → proceed, quarantined rows preserved."""

    def test_recover_proceeds(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset[:-1])
        result = process_checkpoint1_response("RECOVER", diff, REVIEWER, NOW)
        assert result["proceed"] is True

    def test_recover_preserves_quarantined_rows(self, current_dataset):
        quarantine_target = current_dataset[-1]
        diff = build_diff_summary(current_dataset, current_dataset[:-1])
        result = process_checkpoint1_response("RECOVER", diff, REVIEWER, NOW)
        assert len(result["quarantined_rows"]) == 1
        assert result["quarantined_rows"][0]["star_allele"] == quarantine_target["star_allele"]
        assert result["resolution_strategy"] == "recover_quarantine"


class TestRejectKeyword:
    """Documented: REJECT → pipeline aborts immediately."""

    def test_reject_raises_checkpoint_rejected_error(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset)
        with pytest.raises(CheckpointRejectedError):
            process_checkpoint1_response("REJECT", diff, REVIEWER, NOW)

    def test_unknown_keyword_raises_value_error(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset)
        with pytest.raises(ValueError, match="Unknown keyword"):
            process_checkpoint1_response("CONTINUE", diff, REVIEWER, NOW)


class TestTimeoutBehavior:
    """Documented: 12h → reminder; 24h → SUSPENDED state."""

    def _make_time(self, hours_offset: float) -> str:
        base = datetime(2026, 4, 17, 10, 0, 0)
        return (base + timedelta(hours=hours_offset)).isoformat()

    def test_response_within_12h_no_reminder(self, current_dataset):
        notify = MagicMock()
        sent_at = datetime(2026, 4, 17, 10, 0, 0)
        responded_at = self._make_time(6)  # 6 hours later
        diff = build_diff_summary(current_dataset, current_dataset)
        process_checkpoint1_response("APPROVE", diff, REVIEWER, responded_at, notify_fn=notify, sent_at=sent_at)
        notify.assert_not_called()

    def test_response_after_12h_sends_reminder(self, current_dataset):
        notify = MagicMock()
        sent_at = datetime(2026, 4, 17, 10, 0, 0)
        responded_at = self._make_time(13)  # 13 hours later
        diff = build_diff_summary(current_dataset, current_dataset)
        process_checkpoint1_response("APPROVE", diff, REVIEWER, responded_at, notify_fn=notify, sent_at=sent_at)
        notify.assert_called_once_with("reminder", REVIEWER)

    def test_no_response_after_24h_enters_suspended_state(self, current_dataset):
        """Pipeline must enter SUSPENDED (not abort) after 24h."""
        sent_at = datetime(2026, 4, 17, 10, 0, 0)
        responded_at = self._make_time(25)  # 25 hours later
        diff = build_diff_summary(current_dataset, current_dataset)
        with pytest.raises(CheckpointSuspendedError):
            process_checkpoint1_response("APPROVE", diff, REVIEWER, responded_at, sent_at=sent_at)


class TestManifestLogging:
    """Documented: manifest records resolution strategy, reviewer identity, timestamp."""

    def test_manifest_records_approve_details(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset)
        result = process_checkpoint1_response("APPROVE", diff, REVIEWER, NOW)
        manifest = apply_checkpoint1_to_manifest({}, result)
        cp1 = manifest["checkpoint_1"]
        assert cp1["approved_by"] == REVIEWER
        assert cp1["approved_at"] == NOW
        assert cp1["resolution_strategy"] == "delete_quarantine"

    def test_manifest_records_recover_strategy(self, current_dataset):
        diff = build_diff_summary(current_dataset, current_dataset[:-1])
        result = process_checkpoint1_response("RECOVER", diff, REVIEWER, NOW)
        manifest = apply_checkpoint1_to_manifest({}, result)
        assert manifest["checkpoint_1"]["resolution_strategy"] == "recover_quarantine"