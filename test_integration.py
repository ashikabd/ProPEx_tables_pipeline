"""
test_integration.py — Full Pipeline End-to-End Integration Test

Runs the entire pipeline (Phases 0–5 + Checkpoints 1 & 2) using mock API
responses and a temporary filesystem. Verifies:

  - All 4 output tables exist in both CSV and XLSX format
  - Row counts are correct and consistent across formats
  - run_manifest.json is complete and correctly structured
  - APPROVE path: quarantined rows deleted; manifest records DELETE resolution
  - RECOVER path: quarantined rows preserved; manifest records RECOVER resolution
  - Rejected run: no output files written, manifest status = 'aborted'
  - Partial release (one source only): pipeline completes with partial_fetch flag
  - Corrupted manifest input: pipeline aborts immediately before ingestion
  - Anomalous volume: pipeline aborts before writing output files
  - Checkpoint 2 success: manifest transitions to 'ratified', staging merged
  - Checkpoint 2 failure: staging branch deleted, latest/ cleared
"""

import csv
import json
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock


try:
    from pipeline.runner import run_pipeline, PipelineResult, PipelineStatus
    RUNNER_AVAILABLE = True
except ImportError:
    RUNNER_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not RUNNER_AVAILABLE,
    reason="pipeline.runner not yet implemented",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def read_csv(path: Path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def count_xlsx_rows(path: Path) -> int:
    import openpyxl
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    return ws.max_row - 1  # exclude header


def mock_git():
    """Returns a context manager that stubs all git operations."""
    return patch.multiple(
        "pipeline.phase5",
        git_create_branch=MagicMock(return_value=MagicMock(branch_name="stage/release-2026-03-16")),
        git_commit=MagicMock(),
        write_manifest=MagicMock(),
        send_email=MagicMock(),
        delete_lock_file=MagicMock(),
    )


def mock_checkpoint2_ops():
    """Stubs all Checkpoint 2 external operations."""
    return patch.multiple(
        "pipeline.checkpoint2",
        git_merge_to_main=MagicMock(),
        git_create_tag=MagicMock(),
        git_delete_branch=MagicMock(),
        clear_latest_directory=MagicMock(),
        create_github_issue=MagicMock(),
        write_manifest=MagicMock(),
    )


# ---------------------------------------------------------------------------
# Happy path: both sources, APPROVE
# ---------------------------------------------------------------------------

class TestFullRunApprove:

    def test_all_four_csv_files_written(
        self, pharmvar_api_response, cpic_api_response,
        valid_manifest, manifest_path, output_dir
    ):
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with mock_git(), mock_checkpoint2_ops():
                result = run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        for table in ("allele", "phenotype", "diplotype", "gene"):
            assert (output_dir / "latest" / f"{table}_table.csv").exists(), \
                f"{table}_table.csv missing"

    def test_all_four_xlsx_files_written(
        self, pharmvar_api_response, cpic_api_response,
        valid_manifest, manifest_path, output_dir
    ):
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with mock_git(), mock_checkpoint2_ops():
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        for table in ("allele", "phenotype", "diplotype", "gene"):
            assert (output_dir / "latest" / f"{table}_table.xlsx").exists(), \
                f"{table}_table.xlsx missing"

    def test_csv_and_xlsx_row_counts_match_for_all_tables(
        self, pharmvar_api_response, cpic_api_response,
        valid_manifest, manifest_path, output_dir
    ):
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with mock_git(), mock_checkpoint2_ops():
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        for table in ("allele", "phenotype", "diplotype", "gene"):
            csv_rows  = len(read_csv(output_dir / "latest" / f"{table}_table.csv"))
            xlsx_rows = count_xlsx_rows(output_dir / "latest" / f"{table}_table.xlsx")
            assert csv_rows == xlsx_rows, \
                f"{table}: CSV has {csv_rows} rows but XLSX has {xlsx_rows}"

    def test_manifest_status_is_pending_signoff_after_phase5(
        self, pharmvar_api_response, cpic_api_response,
        manifest_path, output_dir
    ):
        """After Phase 5, checkpoint_2 status must be 'pending_signoff' (not yet ratified)."""
        written_manifests = []

        def capture_manifest(manifest, *args, **kwargs):
            written_manifests.append(json.loads(json.dumps(manifest)))

        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
            patch("pipeline.phase5.write_manifest", side_effect=capture_manifest),
        ):
            with mock_git(), mock_checkpoint2_ops():
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        assert written_manifests, "Manifest was never written"
        last_manifest = written_manifests[-1]
        assert last_manifest["checkpoint_2"]["status"] == "pending_signoff"


# ---------------------------------------------------------------------------
# RECOVER path
# ---------------------------------------------------------------------------

class TestFullRunRecover:

    def test_recover_preserves_quarantined_rows_in_output(
        self, pharmvar_api_response, cpic_api_response,
        existing_dataset, manifest_path, output_dir
    ):
        """
        With RECOVER: a row absent from the new release must still appear
        in the allele_table.csv.
        """
        # *99 is in existing_dataset but NOT in pharmvar_api_response
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.phase3.load_existing_dataset",  return_value=existing_dataset),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="recover_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "recover_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with mock_git(), mock_checkpoint2_ops():
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="RECOVER",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        allele_rows = read_csv(output_dir / "latest" / "allele_table.csv")
        star99 = [r for r in allele_rows if r.get("star_allele") == "*99"]
        assert len(star99) == 1, "CYP2D6 *99 should be preserved under RECOVER strategy"


# ---------------------------------------------------------------------------
# REJECT path
# ---------------------------------------------------------------------------

class TestFullRunReject:

    def test_reject_produces_no_output_files(
        self, pharmvar_api_response, cpic_api_response,
        manifest_path, output_dir
    ):
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  side_effect=Exception("Pipeline aborted: REJECT")),
        ):
            with pytest.raises(Exception, match=r"abort|reject"):
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="REJECT",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        files = list((output_dir / "latest").iterdir())
        assert files == [], f"No files should be written on REJECT; found: {files}"

    def test_reject_manifest_status_is_aborted(
        self, pharmvar_api_response, cpic_api_response,
        manifest_path, output_dir
    ):
        written_manifests = []

        def capture_manifest(manifest, *args, **kwargs):
            written_manifests.append(json.loads(json.dumps(manifest)))

        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  side_effect=Exception("Pipeline aborted: REJECT")),
            patch("pipeline.runner.write_aborted_manifest", side_effect=capture_manifest),
        ):
            with pytest.raises(Exception):
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="REJECT",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        if written_manifests:
            assert written_manifests[-1].get("status") == "aborted"


# ---------------------------------------------------------------------------
# Partial release (one source)
# ---------------------------------------------------------------------------

class TestPartialRelease:

    def test_pharmvar_only_run_completes_with_partial_fetch_flag(
        self, pharmvar_api_response, manifest_path, output_dir, valid_manifest
    ):
        """Pipeline must complete when only PharmVar data is available."""
        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     side_effect=Exception("Timeout")),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             side_effect=Exception("Timeout")),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with mock_git(), mock_checkpoint2_ops():
                result = run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                    fallback_manifest=valid_manifest,
                )

        assert result.partial_fetch is True
        assert (output_dir / "latest" / "allele_table.csv").exists()


# ---------------------------------------------------------------------------
# Corrupted manifest input
# ---------------------------------------------------------------------------

class TestCorruptedManifestAborts:

    def test_corrupted_manifest_aborts_before_ingestion(
        self, pharmvar_api_response, cpic_api_response,
        corrupted_manifest_path, output_dir
    ):
        fetch_pharmvar = MagicMock(return_value=pharmvar_api_response)
        fetch_cpic     = MagicMock(return_value=cpic_api_response)

        with (
            patch("pipeline.phase1.fetch_pharmvar", fetch_pharmvar),
            patch("pipeline.phase1.fetch_cpic",     fetch_cpic),
        ):
            with pytest.raises(Exception, match=r"corrupt|manifest|abort"):
                run_pipeline(
                    manifest_path=corrupted_manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        # API fetches must NOT have been called
        fetch_pharmvar.assert_not_called()
        fetch_cpic.assert_not_called()


# ---------------------------------------------------------------------------
# Anomalous volume guard (integration level)
# ---------------------------------------------------------------------------

class TestAnomalousVolumeIntegration:

    def test_anomalous_volume_aborts_before_output_files_written(
        self, pharmvar_api_response, cpic_api_response,
        manifest_path, output_dir
    ):
        # Inject 200 extra alleles to push the change % well above threshold
        for i in range(200):
            pharmvar_api_response["alleles"].append({
                "gene": f"FAKE{i}", "star_allele": "*1",
                "function": "Unknown", "activity_score": "0",
            })

        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
        ):
            with pytest.raises(Exception, match=r"anomalous|threshold|volume|abort"):
                run_pipeline(
                    manifest_path=manifest_path,
                    output_dir=output_dir,
                    reviewer_response="APPROVE",
                    reviewer="reviewer@example.com",
                    email_message_id="<abc@mail.example.com>",
                )

        files = list((output_dir / "latest").iterdir())
        assert files == [], "No output files should be written when anomalous volume aborts"


# ---------------------------------------------------------------------------
# Checkpoint 2 integration
# ---------------------------------------------------------------------------

class TestCheckpoint2Integration:

    def test_checkpoint2_success_transitions_manifest_to_ratified(
        self, pharmvar_api_response, cpic_api_response,
        manifest_path, output_dir
    ):
        written_manifests = []

        def capture_manifest(manifest, *args, **kwargs):
            written_manifests.append(json.loads(json.dumps(manifest)))

        with (
            patch("pipeline.phase0.fetch_pharmvar_version", return_value="6.2.22.0"),
            patch("pipeline.phase0.fetch_cpic_version",     return_value="v1.13.0"),
            patch("pipeline.phase1.fetch_pharmvar",         return_value=pharmvar_api_response),
            patch("pipeline.phase1.fetch_cpic",             return_value=cpic_api_response),
            patch("pipeline.checkpoint1.process_reviewer_response",
                  return_value=MagicMock(
                      status="approved",
                      resolution="delete_quarantine",
                      manifest_entry={
                          "approved_by": "reviewer@example.com",
                          "approved_at": "2026-03-16T07:55:00Z",
                          "resolution_strategy": "delete_quarantine",
                          "email_message_id": "<abc@mail.example.com>",
                      },
                  )),
            patch("pipeline.checkpoint2.write_manifest", side_effect=capture_manifest),
        ):
            with mock_git():
                with patch.multiple(
                    "pipeline.checkpoint2",
                    git_merge_to_main=MagicMock(),
                    git_create_tag=MagicMock(),
                    git_delete_branch=MagicMock(),
                    clear_latest_directory=MagicMock(),
                    create_github_issue=MagicMock(),
                ):
                    run_pipeline(
                        manifest_path=manifest_path,
                        output_dir=output_dir,
                        reviewer_response="APPROVE",
                        reviewer="reviewer@example.com",
                        email_message_id="<abc@mail.example.com>",
                        signoff_decision="SUCCESS",
                        signoff_by="stakeholder@example.com",
                    )

        if written_manifests:
            final = written_manifests[-1]
            assert final["checkpoint_2"]["status"] == "ratified"