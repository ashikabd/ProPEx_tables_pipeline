"""
propex_tests/test_phase3.py — Phase 3: Differential Change Engine

Tests cover:
  - New rows appended correctly
  - Updated values applied to existing records
  - APPROVE strategy: quarantined (missing) rows permanently removed and archived
  - RECOVER strategy: quarantined rows preserved in active dataset
  - Source-aware preservation: absent field in new release retains old value
  - Absence of a field ≠ deletion (old value kept + logged in manifest)
  - Anomalous volume guard: change % above threshold aborts even if approved
  - No-change silence: unchanged rows produce no log output
  - Partial releases: pipeline handles data for only one source without failing
  - Manifest logs every field-level preservation and row-level resolution
"""

import pytest
from unittest.mock import patch, MagicMock


try:
    from pipeline.phase3 import (
        compute_diff,
        apply_diff,
        DiffResult,
        ResolutionStrategy,
        AnomalousChangeError,
    )
    PHASE3_AVAILABLE = True
except ImportError:
    PHASE3_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not PHASE3_AVAILABLE,
    reason="pipeline.phase3 not yet implemented",
)


# ---------------------------------------------------------------------------
# New rows
# ---------------------------------------------------------------------------

class TestNewRows:

    def test_new_allele_appended_to_dataset(self, existing_dataset, pharmvar_api_response):
        """An allele present in the new release but not in the dataset must be added."""
        pharmvar_api_response["alleles"].append({
            "gene": "CYP2D6",
            "star_allele": "*5",
            "function": "No Function",
            "activity_score": "0",
        })
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        assert any(r["star_allele"] == "*5" for r in diff.added)

    def test_added_row_count_correct(self, existing_dataset, pharmvar_api_response):
        pharmvar_api_response["alleles"].append({
            "gene": "DPYD", "star_allele": "*2A",
            "function": "No Function", "activity_score": "0",
        })
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE)
        new_genes = [r for r in result.dataset if r["gene"] == "DPYD"]
        assert len(new_genes) == 1


# ---------------------------------------------------------------------------
# Updated rows
# ---------------------------------------------------------------------------

class TestUpdatedRows:

    def test_changed_function_value_updated_in_dataset(
        self, existing_dataset, pharmvar_api_response
    ):
        """A changed field value in an existing row must be applied."""
        for allele in pharmvar_api_response["alleles"]:
            if allele["gene"] == "CYP2D6" and allele["star_allele"] == "*1":
                allele["function"] = "Increased Function"

        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE)

        updated_row = next(
            r for r in result.dataset
            if r["gene"] == "CYP2D6" and r["star_allele"] == "*1"
        )
        assert updated_row["function"] == "Increased Function"

    def test_update_count_reported_correctly(
        self, existing_dataset, pharmvar_api_response
    ):
        for allele in pharmvar_api_response["alleles"]:
            if allele["gene"] == "CYP2D6" and allele["star_allele"] == "*1":
                allele["function"] = "Increased Function"

        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        assert diff.updated_count == 1


# ---------------------------------------------------------------------------
# Quarantine — APPROVE strategy (delete)
#
# existing_dataset contains CYP2D6 *99 explicitly.
# pharmvar_api_response does NOT contain *99.
# This relationship is documented in conftest.py and must be kept in sync.
# ---------------------------------------------------------------------------

class TestQuarantineApproveStrategy:

    def test_missing_row_quarantined_on_diff(
        self, existing_dataset, pharmvar_api_response
    ):
        """
        CYP2D6 *99 exists in existing_dataset but is absent from pharmvar_api_response.
        It must appear in diff.quarantined — not be silently ignored.
        """
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        quarantined_keys = [(r["gene"], r["star_allele"]) for r in diff.quarantined]
        assert ("CYP2D6", "*99") in quarantined_keys, (
            "CYP2D6 *99 is in existing_dataset but absent from pharmvar_api_response; "
            "check conftest.py if this fails unexpectedly."
        )

    def test_approve_strategy_removes_quarantined_row(
        self, existing_dataset, pharmvar_api_response
    ):
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        remaining_keys = [(r["gene"], r["star_allele"]) for r in result.dataset]
        assert ("CYP2D6", "*99") not in remaining_keys

    def test_approve_strategy_archives_removed_row(
        self, existing_dataset, pharmvar_api_response
    ):
        """Deleted rows must be archived, not just dropped."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        archived_keys = [(r["gene"], r["star_allele"]) for r in result.archived]
        assert ("CYP2D6", "*99") in archived_keys

    def test_approve_strategy_does_not_archive_to_active_dataset(
        self, existing_dataset, pharmvar_api_response
    ):
        """Sanity check: archived rows must not also appear in the active dataset."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        active_keys = {(r["gene"], r["star_allele"]) for r in result.dataset}
        for archived_row in result.archived:
            assert (archived_row["gene"], archived_row["star_allele"]) not in active_keys, (
                f"Row {archived_row} appears in both archived and active dataset."
            )

    def test_rows_removed_count_correct_on_approve(
        self, existing_dataset, pharmvar_api_response
    ):
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        assert result.rows_removed == 1


# ---------------------------------------------------------------------------
# Quarantine — RECOVER strategy (preserve)
# ---------------------------------------------------------------------------

class TestQuarantineRecoverStrategy:

    def test_recover_strategy_preserves_quarantined_row(
        self, existing_dataset, pharmvar_api_response
    ):
        """RECOVER must keep the quarantined row in the active dataset."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.RECOVER_QUARANTINE
        )
        remaining_keys = [(r["gene"], r["star_allele"]) for r in result.dataset]
        assert ("CYP2D6", "*99") in remaining_keys

    def test_recover_strategy_rows_removed_is_zero(
        self, existing_dataset, pharmvar_api_response
    ):
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.RECOVER_QUARANTINE
        )
        assert result.rows_removed == 0

    def test_recover_strategy_does_not_archive_row(
        self, existing_dataset, pharmvar_api_response
    ):
        """A recovered row must NOT appear in archived — it's still active."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.RECOVER_QUARANTINE
        )
        archived_keys = [(r["gene"], r["star_allele"]) for r in result.archived]
        assert ("CYP2D6", "*99") not in archived_keys

    def test_recover_strategy_manifest_logs_recovery(
        self, existing_dataset, pharmvar_api_response
    ):
        """Manifest must record which rows were preserved via RECOVER."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.RECOVER_QUARANTINE
        )
        recovered_log = [
            e for e in result.manifest_entries
            if e.get("resolution") == "recover_quarantine"
        ]
        assert any(
            e["gene"] == "CYP2D6" and e["star_allele"] == "*99"
            for e in recovered_log
        )


# ---------------------------------------------------------------------------
# Source-aware field preservation
# ---------------------------------------------------------------------------

class TestSourceAwarePreservation:

    def test_absent_field_in_new_release_retains_old_value(
        self, existing_dataset, pharmvar_response_partial_fields
    ):
        """
        CYP2D6 *4 loses 'activity_score' in the new release.
        The old value ('0.0') must be retained — absence ≠ deletion.
        """
        diff = compute_diff(
            existing=existing_dataset,
            incoming=pharmvar_response_partial_fields["alleles"],
        )
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        star4 = next(
            (r for r in result.dataset
             if r["gene"] == "CYP2D6" and r["star_allele"] == "*4"),
            None,
        )
        assert star4 is not None, "CYP2D6 *4 should still exist in the dataset"
        assert star4.get("activity_score") == "0.0", (
            f"Expected activity_score='0.0' (preserved from existing_dataset), "
            f"got {star4.get('activity_score')!r}"
        )

    def test_preserved_field_logged_in_manifest(
        self, existing_dataset, pharmvar_response_partial_fields
    ):
        """Every field-level preservation must be recorded in the manifest."""
        diff = compute_diff(
            existing=existing_dataset,
            incoming=pharmvar_response_partial_fields["alleles"],
        )
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        preservation_entries = [
            e for e in result.manifest_entries
            if e.get("type") == "field_preservation"
        ]
        assert any(
            e["gene"] == "CYP2D6"
            and e["star_allele"] == "*4"
            and e["field"] == "activity_score"
            for e in preservation_entries
        )

    def test_preservation_reason_recorded_as_field_absent(
        self, existing_dataset, pharmvar_response_partial_fields
    ):
        diff = compute_diff(
            existing=existing_dataset,
            incoming=pharmvar_response_partial_fields["alleles"],
        )
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        entry = next(
            (e for e in result.manifest_entries
             if e.get("type") == "field_preservation"
             and e.get("field") == "activity_score"),
            None,
        )
        assert entry is not None, "No field_preservation manifest entry found for activity_score"
        assert "absent" in entry.get("reason", "").lower(), (
            f"Expected reason to contain 'absent', got: {entry.get('reason')!r}"
        )


# ---------------------------------------------------------------------------
# Anomalous volume guard
# ---------------------------------------------------------------------------

class TestAnomalousVolumeGuard:

    def test_large_change_percentage_aborts_even_if_approved(self, existing_dataset):
        """
        If the percentage of changed rows (relative to existing dataset size)
        exceeds the defined threshold, the pipeline must abort.

        This test changes every existing row AND adds 100 new rows so that
        the changed-row ratio vs. existing dataset is 100%, well above 0.5.
        New rows are not counted in the denominator — only mutations/deletions
        of existing rows are — so implementations must use len(existing_dataset)
        as the denominator, not len(incoming).
        """
        massive_change = [
            {
                "gene": r["gene"],
                "star_allele": r["star_allele"],
                "function": "COMPLETELY DIFFERENT",
                "activity_score": "9.9",
            }
            for r in existing_dataset
        ]
        for i in range(100):
            massive_change.append({
                "gene": "FAKE_GENE",
                "star_allele": f"*{i}",
                "function": "Unknown",
                "activity_score": "0",
            })

        diff = compute_diff(existing=existing_dataset, incoming=massive_change)

        with pytest.raises(AnomalousChangeError, match=r"threshold|anomalous|volume|abort"):
            apply_diff(
                existing_dataset,
                diff,
                strategy=ResolutionStrategy.DELETE_QUARANTINE,
                anomaly_threshold=0.5,
            )

    def test_change_within_threshold_does_not_abort(
        self, existing_dataset, pharmvar_api_response
    ):
        """Normal-sized changes must proceed without raising AnomalousChangeError."""
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset,
            diff,
            strategy=ResolutionStrategy.DELETE_QUARANTINE,
            anomaly_threshold=0.5,
        )
        assert result is not None


# ---------------------------------------------------------------------------
# No-change silence
# ---------------------------------------------------------------------------

class TestNoChangeSilence:

    def test_unchanged_rows_produce_no_diff_entries(self, existing_dataset):
        """Rows with no changes must not appear in added, updated, or quarantined."""
        diff = compute_diff(existing=existing_dataset, incoming=existing_dataset)
        assert diff.added_count == 0
        assert diff.updated_count == 0
        assert len(diff.quarantined) == 0

    def test_unchanged_rows_skipped_in_manifest(self, existing_dataset):
        """
        No data-change entries should be logged when nothing changed.
        Implementations may log a summary/no-op entry — this test only
        checks that no field_preservation or quarantine resolution entries
        are produced, not that manifest_entries is strictly empty.
        """
        diff = compute_diff(existing=existing_dataset, incoming=existing_dataset)
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        change_entries = [
            e for e in result.manifest_entries
            if e.get("type") in {"field_preservation", "recover_quarantine", "delete_quarantine"}
        ]
        assert change_entries == [], (
            f"Expected no change manifest entries on a no-op diff, got: {change_entries}"
        )


# ---------------------------------------------------------------------------
# Partial releases
# ---------------------------------------------------------------------------

class TestPartialReleases:

    def test_pharmvar_only_release_processes_without_error(
        self, existing_dataset, pharmvar_api_response
    ):
        """A release containing only PharmVar data must proceed without failure."""
        diff = compute_diff(
            existing=existing_dataset,
            incoming=pharmvar_api_response["alleles"],
            source="pharmvar",
        )
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        assert result is not None

    def test_pharmvar_only_release_does_not_touch_cpic_only_rows(
        self, existing_dataset, pharmvar_api_response
    ):
        """
        When source='pharmvar', rows that originated solely from CPIC
        must not be quarantined or modified, even if absent from the
        PharmVar response.
        """
        # Add a CPIC-only row to existing_dataset
        cpic_only_row = {
            "gene": "CYP3A5",
            "star_allele": "*3",
            "activity_score": "0.0",
            "function": "No Function",
            "phenotype": "Poor Metabolizer",
            "source": "cpic",
        }
        dataset_with_cpic = existing_dataset + [cpic_only_row]

        diff = compute_diff(
            existing=dataset_with_cpic,
            incoming=pharmvar_api_response["alleles"],
            source="pharmvar",
        )
        result = apply_diff(
            dataset_with_cpic, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )
        remaining_keys = [(r["gene"], r["star_allele"]) for r in result.dataset]
        assert ("CYP3A5", "*3") in remaining_keys, (
            "CPIC-only row should not be removed during a pharmvar-only partial release."
        )

    def test_adding_new_alleles_without_changing_existing_gene_data(
        self, existing_dataset, pharmvar_api_response
    ):
        """
        Partial release scenario: only new alleles added, no existing rows updated.
        Existing data must remain intact.
        """
        pharmvar_api_response["alleles"].append({
            "gene": "TPMT",
            "star_allele": "*3A",
            "function": "Decreased Function",
            "activity_score": "0.5",
        })
        diff = compute_diff(existing=existing_dataset, incoming=pharmvar_api_response["alleles"])
        result = apply_diff(
            existing_dataset, diff, strategy=ResolutionStrategy.DELETE_QUARANTINE
        )

        cyp2c19 = next(
            (r for r in result.dataset
             if r["gene"] == "CYP2C19" and r["star_allele"] == "*1"),
            None,
        )
        assert cyp2c19 is not None, "Existing CYP2C19 *1 must survive a partial release."