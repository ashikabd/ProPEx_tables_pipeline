"""
pipeline/Checkpoint 1 — Manual Review & Approval
Holds the pipeline after Phase 2, processes reviewer responses, and manages
smart timeouts.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class CheckpointStatus(Enum):
    APPROVED = "approved"
    RECOVERED = "recovered"
    REJECTED = "rejected"
    SUSPENDED = "suspended"   # 24-hour timeout exceeded
    PENDING = "pending"


class ResolutionStrategy(Enum):
    DELETE_QUARANTINE = "delete_quarantine"   # APPROVE keyword
    RECOVER_QUARANTINE = "recover_quarantine" # RECOVER keyword
    ABORT = "abort"                           # REJECT keyword
    NONE = "none"                             # no decision yet


class TimeoutState(Enum):
    OK = "ok"                     # within window
    REMINDER_DUE = "reminder_due" # 12-hour mark passed
    SUSPENDED = "suspended"        # 24-hour mark passed


# ---------------------------------------------------------------------------
# Timeout thresholds (seconds)
# ---------------------------------------------------------------------------
REMINDER_THRESHOLD_S = 12 * 3600   # 12 hours
SUSPEND_THRESHOLD_S  = 24 * 3600   # 24 hours


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------

@dataclass
class CheckpointResult:
    status: CheckpointStatus
    resolution_strategy: ResolutionStrategy
    approved_by: Optional[str] = None
    approved_at: Optional[str] = None  # ISO-8601 string
    email_message_id: Optional[str] = None
    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def check_timeout(submitted_at: datetime) -> TimeoutState:
    """
    Given the datetime when Checkpoint 1 was entered, return the current
    timeout state relative to now (UTC).
    """
    now = datetime.now(timezone.utc)
    # Ensure submitted_at is timezone-aware
    if submitted_at.tzinfo is None:
        submitted_at = submitted_at.replace(tzinfo=timezone.utc)

    elapsed = (now - submitted_at).total_seconds()

    if elapsed >= SUSPEND_THRESHOLD_S:
        return TimeoutState.SUSPENDED
    if elapsed >= REMINDER_THRESHOLD_S:
        return TimeoutState.REMINDER_DUE
    return TimeoutState.OK


def process_reviewer_response(
    response_text: str,
    reviewer: Optional[str] = None,
    email_message_id: Optional[str] = None,
) -> CheckpointResult:
    """
    Parse the reviewer's email reply and return a CheckpointResult.

    The first occurrence of APPROVE, RECOVER, or REJECT (case-insensitive)
    in the response determines the outcome.

    Raises ValueError if no recognised keyword is found.
    """
    upper = response_text.upper()

    # Order matters: check RECOVER before APPROVE to avoid substring match
    if "RECOVER" in upper:
        keyword_idx = upper.index("RECOVER")
        approve_idx = upper.find("APPROVE")
        # If APPROVE also appears, pick whichever comes first
        if approve_idx != -1 and approve_idx < keyword_idx:
            status = CheckpointStatus.APPROVED
            strategy = ResolutionStrategy.DELETE_QUARANTINE
        else:
            status = CheckpointStatus.RECOVERED
            strategy = ResolutionStrategy.RECOVER_QUARANTINE
    elif "APPROVE" in upper:
        status = CheckpointStatus.APPROVED
        strategy = ResolutionStrategy.DELETE_QUARANTINE
    elif "REJECT" in upper:
        status = CheckpointStatus.REJECTED
        strategy = ResolutionStrategy.ABORT
    else:
        raise ValueError(
            f"No recognised keyword (APPROVE / RECOVER / REJECT) in response: "
            f"{response_text!r}"
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    return CheckpointResult(
        status=status,
        resolution_strategy=strategy,
        approved_by=reviewer,
        approved_at=now_iso,
        email_message_id=email_message_id,
    )


def build_manifest_entry(result: CheckpointResult) -> Dict[str, Any]:
    """
    Serialize a CheckpointResult into the checkpoint_1 dict that goes into
    run_manifest.json.
    """
    return {
        "approved_by": result.approved_by,
        "approved_at": result.approved_at,
        "resolution_strategy": result.resolution_strategy.value,
        "email_message_id": result.email_message_id,
        "status": result.status.value,
    }