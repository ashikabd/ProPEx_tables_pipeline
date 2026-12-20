"""
propex_tests/test_phase5_cp2.py — Phase 5 + Checkpoint 2: Git Commit & Stakeholder Sign-off
================================================================================
Tests the release finalization flow:
  - Phase 5: Outputs committed to a staging branch (not main)
  - Staging branch named by convention: stage/release-YYYY-MM-DD
  - Completion email sent with diff summary + file links
  - Checkpoint 2: Stakeholder sign-off required before merge to main
  - SUCCESS keyword → branch merged to main, manifest marked ratified
  - FAILURE keyword → branch deleted, incident ticket created
  - Manifest records branch name, merge status, signoff identity + timestamp
"""

import pytest
from unittest.mock import MagicMock, call
from datetime import datetime


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

class StakeholderRejectedError(Exception):
    """Raised when stakeholder sends FAILURE at Checkpoint 2."""
    pass


def generate_branch_name(run_date: str) -> str:
    """
    Documented: staging branch named stage/release-YYYY-MM-DD.
    """
    return f"stage/release-{run_date}"


def run_phase5(
    dataset: list,
    changelog: dict,
    csv_path: str,
    xlsx_path: str,
    run_date: str,
    git_fn,
    email_fn,
) -> dict:
    """
    Phase 5: Commit outputs to staging branch and send completion email.
    Returns {'proceed': True, 'branch': str, 'commit_sha': str}
    """
    branch = generate_branch_name(run_date)

    # Create branch + commit
    commit_sha = git_fn(branch=branch, files=[csv_path, xlsx_path])

    # Build diff summary for email
    summary = {
        "rows_added":   len(changelog.get("added", [])),
        "rows_updated": len(changelog.get("updated", [])),
        "rows_removed": len(changelog.get("removed", [])),
        "branch":       branch,
        "csv_path":     csv_path,
        "xlsx_path":    xlsx_path,
    }
    email_fn(summary)

    return {"proceed": True, "branch": branch, "commit_sha": commit_sha}


def process_checkpoint2(
    keyword: str,
    branch: str,
    stakeholder_email: str,
    signed_at: str,
    git_merge_fn,
    git_delete_branch_fn,
    incident_fn,
    manifest: dict,
) -> dict:
    """
    Checkpoint 2: Process stakeholder sign-off.
    SUCCESS → merge branch to main, update manifest.
    FAILURE → delete branch, create incident ticket.
    """
    kw = keyword.strip().upper()

    if kw == "SUCCESS":
        git_merge_fn(branch=branch, target="main")
        manifest["checkpoint_2"] = {
            "status": "ratified",
            "signoff_by": stakeholder_email,
            "signoff_at": signed_at,
            "branch_merged": branch,
        }
        return {"proceed": True, "status": "ratified", "manifest": manifest}

    elif kw == "FAILURE":
        git_delete_branch_fn(branch=branch)
        incident_fn(branch=branch, reported_by=stakeholder_email)
        manifest["checkpoint_2"] = {
            "status": "failed",
            "signoff_by": stakeholder_email,
            "signoff_at": signed_at,
            "branch_deleted": branch,
        }
        raise StakeholderRejectedError(f"Stakeholder reported FAILURE. Branch '{branch}' deleted.")

    else:
        raise ValueError(f"Unknown Checkpoint 2 keyword: '{keyword}'. Expected SUCCESS or FAILURE.")


# ─── Tests ───────────────────────────────────────────────────────────────────

RUN_DATE = "2026-04-17"
BRANCH = "stage/release-2026-04-17"
STAKEHOLDER = "stakeholder@example.com"
SIGNED_AT = "2026-04-17T14:00:00"

@pytest.fixture
def base_manifest():
    return {
        "run_timestamp": "2026-04-17T08:00:00Z",
        "pharmvar_version": "6.2.21.1",
        "cpic_version": "v1.12.0",
        "checkpoint_1": {"status": "approved"},
    }

@pytest.fixture
def sample_changelog():
    return {
        "added":   [("CYP3A5", "*1")],
        "updated": [("CYP2D6", "*1")],
        "removed": [],
        "preserved": [],
    }


class TestBranchNaming:
    """Documented: staging branch named stage/release-YYYY-MM-DD."""

    def test_branch_name_format(self):
        branch = generate_branch_name("2026-04-17")
        assert branch == "stage/release-2026-04-17"

    def test_branch_name_uses_run_date(self):
        assert "2026-01-15" in generate_branch_name("2026-01-15")

    def test_branch_prefix_is_stage_release(self):
        assert generate_branch_name("2026-04-17").startswith("stage/release-")


class TestPhase5Commit:
    """Documented: outputs committed to staging branch, completion email sent."""

    def test_git_commit_called_with_staging_branch(self, sample_changelog):
        git_fn = MagicMock(return_value="deadbeef")
        email_fn = MagicMock()
        result = run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        git_fn.assert_called_once()
        call_kwargs = git_fn.call_args[1]
        assert call_kwargs["branch"] == BRANCH

    def test_both_output_files_committed(self, sample_changelog):
        git_fn = MagicMock(return_value="deadbeef")
        email_fn = MagicMock()
        run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        files_committed = git_fn.call_args[1]["files"]
        assert "/out/propex.csv" in files_committed
        assert "/out/propex.xlsx" in files_committed

    def test_completion_email_sent_after_commit(self, sample_changelog):
        git_fn = MagicMock(return_value="deadbeef")
        email_fn = MagicMock()
        run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        email_fn.assert_called_once()

    def test_email_contains_diff_summary(self, sample_changelog):
        git_fn = MagicMock(return_value="deadbeef")
        email_fn = MagicMock()
        run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        summary = email_fn.call_args[0][0]
        assert "rows_added" in summary
        assert "rows_updated" in summary
        assert "branch" in summary

    def test_email_includes_file_links(self, sample_changelog):
        git_fn = MagicMock(return_value="deadbeef")
        email_fn = MagicMock()
        run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        summary = email_fn.call_args[0][0]
        assert summary["csv_path"] == "/out/propex.csv"
        assert summary["xlsx_path"] == "/out/propex.xlsx"

    def test_commit_sha_returned(self, sample_changelog):
        git_fn = MagicMock(return_value="abc12345")
        email_fn = MagicMock()
        result = run_phase5(
            [], sample_changelog, "/out/propex.csv", "/out/propex.xlsx",
            RUN_DATE, git_fn, email_fn
        )
        assert result["commit_sha"] == "abc12345"


class TestCheckpoint2Success:
    """Documented: SUCCESS → branch merged to main, manifest marked ratified."""

    def test_success_merges_branch_to_main(self, base_manifest):
        merge_fn = MagicMock()
        result = process_checkpoint2(
            "SUCCESS", BRANCH, STAKEHOLDER, SIGNED_AT,
            git_merge_fn=merge_fn,
            git_delete_branch_fn=MagicMock(),
            incident_fn=MagicMock(),
            manifest=base_manifest,
        )
        merge_fn.assert_called_once_with(branch=BRANCH, target="main")
        assert result["status"] == "ratified"

    def test_success_marks_manifest_ratified(self, base_manifest):
        result = process_checkpoint2(
            "SUCCESS", BRANCH, STAKEHOLDER, SIGNED_AT,
            git_merge_fn=MagicMock(),
            git_delete_branch_fn=MagicMock(),
            incident_fn=MagicMock(),
            manifest=base_manifest,
        )
        cp2 = result["manifest"]["checkpoint_2"]
        assert cp2["status"] == "ratified"
        assert cp2["signoff_by"] == STAKEHOLDER
        assert cp2["signoff_at"] == SIGNED_AT
        assert cp2["branch_merged"] == BRANCH

    def test_success_case_insensitive(self, base_manifest):
        result = process_checkpoint2(
            "success", BRANCH, STAKEHOLDER, SIGNED_AT,
            git_merge_fn=MagicMock(),
            git_delete_branch_fn=MagicMock(),
            incident_fn=MagicMock(),
            manifest=base_manifest,
        )
        assert result["status"] == "ratified"


class TestCheckpoint2Failure:
    """Documented: FAILURE → branch deleted, incident ticket created."""

    def test_failure_deletes_branch(self, base_manifest):
        delete_fn = MagicMock()
        with pytest.raises(StakeholderRejectedError):
            process_checkpoint2(
                "FAILURE", BRANCH, STAKEHOLDER, SIGNED_AT,
                git_merge_fn=MagicMock(),
                git_delete_branch_fn=delete_fn,
                incident_fn=MagicMock(),
                manifest=base_manifest,
            )
        delete_fn.assert_called_once_with(branch=BRANCH)

    def test_failure_creates_incident_ticket(self, base_manifest):
        incident_fn = MagicMock()
        with pytest.raises(StakeholderRejectedError):
            process_checkpoint2(
                "FAILURE", BRANCH, STAKEHOLDER, SIGNED_AT,
                git_merge_fn=MagicMock(),
                git_delete_branch_fn=MagicMock(),
                incident_fn=incident_fn,
                manifest=base_manifest,
            )
        incident_fn.assert_called_once()

    def test_failure_does_not_merge(self, base_manifest):
        merge_fn = MagicMock()
        with pytest.raises(StakeholderRejectedError):
            process_checkpoint2(
                "FAILURE", BRANCH, STAKEHOLDER, SIGNED_AT,
                git_merge_fn=merge_fn,
                git_delete_branch_fn=MagicMock(),
                incident_fn=MagicMock(),
                manifest=base_manifest,
            )
        merge_fn.assert_not_called()

    def test_failure_marks_manifest_as_failed(self, base_manifest):
        with pytest.raises(StakeholderRejectedError):
            process_checkpoint2(
                "FAILURE", BRANCH, STAKEHOLDER, SIGNED_AT,
                git_merge_fn=MagicMock(),
                git_delete_branch_fn=MagicMock(),
                incident_fn=MagicMock(),
                manifest=base_manifest,
            )
        assert base_manifest["checkpoint_2"]["status"] == "failed"
        assert base_manifest["checkpoint_2"]["branch_deleted"] == BRANCH

    def test_unknown_keyword_raises(self, base_manifest):
        with pytest.raises(ValueError, match="Unknown Checkpoint 2 keyword"):
            process_checkpoint2(
                "APPROVE", BRANCH, STAKEHOLDER, SIGNED_AT,
                git_merge_fn=MagicMock(),
                git_delete_branch_fn=MagicMock(),
                incident_fn=MagicMock(),
                manifest=base_manifest,
            )