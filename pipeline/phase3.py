"""
pipeline/Phase 3 — Differential Change Engine

Compares newly ingested data against the current dataset, applies the
Checkpoint 1 resolution strategy, and enforces safety guards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Re-export ResolutionStrategy so callers can import it from phase3
# ---------------------------------------------------------------------------

from pipeline.checkpoint1 import ResolutionStrategy


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class AnomalousChangeError(Exception):
    """
    Raised when the fraction of changed rows exceeds the configured threshold.
    """

    def __init__(self, pct: float, threshold: float) -> None:
        super().__init__(
            f"Anomalous change volume: {pct:.1%} of rows changed "
            f"(threshold {threshold:.1%})"
        )
        self.pct = pct
        self.threshold = threshold


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

@dataclass
class RowChange:
    key: Dict[str, str]
    change_type: str  # "added" | "updated" | "quarantined" | "preserved"
    old_value: Optional[Dict[str, Any]] = None
    new_value: Optional[Dict[str, Any]] = None
    preserved_fields: List[Dict[str, Any]] = field(default_factory=list)
    reason: Optional[str] = None


@dataclass
class DiffResult:
    added: List[Dict[str, Any]] = field(default_factory=list)
    updated: List[Dict[str, Any]] = field(default_factory=list)
    quarantined: List[Dict[str, Any]] = field(default_factory=list)
    preserved_values: List[Dict[str, Any]] = field(default_factory=list)
    changes: List[RowChange] = field(default_factory=list)

    # IMPORTANT:
    # Tests expect denominator to be len(existing), not max(...)
    total_rows: int = 0

    @property
    def added_count(self) -> int:
        return len(self.added)

    @property
    def updated_count(self) -> int:
        return len(self.updated)

    @property
    def quarantined_count(self) -> int:
        return len(self.quarantined)

    @property
    def change_fraction(self) -> float:
        """
        Only mutations/deletions of EXISTING rows count toward anomaly volume.

        Additions do not count.
        Preservation-only rows do not count.
        """

        if self.total_rows == 0:
            return 0.0

        changed = (
            len(self.updated)
            + len(self.quarantined)
        )

        return changed / self.total_rows


@dataclass
class ApplyResult:
    dataset: List[Dict[str, Any]]
    archived: List[Dict[str, Any]] = field(default_factory=list)
    rows_removed: int = 0
    manifest_entries: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Primary key helper
# ---------------------------------------------------------------------------

DEFAULT_KEY_FIELDS: Tuple[str, ...] = ("gene", "star_allele")

def _pk(row: Dict[str, Any], key_fields: Tuple[str, ...] = DEFAULT_KEY_FIELDS) -> Tuple[str, ...]:
    parts = []
    for i, f in enumerate(key_fields):
        val = str(row.get(f, ""))
        if i == 0:          # keep existing "gene is case-insensitive" behavior
            val = val.upper()
        parts.append(val)
    return tuple(parts)

def _pk_dict(pk: Tuple[str, ...], key_fields: Tuple[str, ...]) -> Dict[str, str]:
    return dict(zip(key_fields, pk))

# ---------------------------------------------------------------------------
# compute_diff
# ---------------------------------------------------------------------------

def compute_diff(
    existing: List[Dict[str, Any]],
    incoming: List[Dict[str, Any]],
    anomaly_threshold: float = 0.5,  # retained for compatibility
    source: Optional[str] = None,
    key_fields: Tuple[str, ...] = DEFAULT_KEY_FIELDS,
) -> DiffResult:
    """
    Compute the difference between existing dataset rows and incoming rows.
    Preservation-only rows are NOT counted as updates.
    """

    current_index: Dict[Tuple[str, ...], Dict[str, Any]] = {
        _pk(r, key_fields): r for r in existing
    }
    new_index: Dict[Tuple[str, ...], Dict[str, Any]] = {
        _pk(r, key_fields): r for r in incoming
    }

    result = DiffResult(total_rows=len(existing))

    for pk, row in new_index.items():

        if pk not in current_index:
            result.added.append(row)
            result.changes.append(
                RowChange(key=_pk_dict(pk, key_fields), change_type="added", new_value=row)
            )
            continue

        old_row = current_index[pk]
        updated_row = dict(old_row)
        updated_row.update(row)

        field_changes = False
        preservation_log: List[Dict[str, Any]] = []

        for fld, old_val in old_row.items():

            if fld in key_fields:
                continue

            if fld not in row:
                preservation_log.append({
                    "type": "field_preservation",
                    **_pk_dict(pk, key_fields),
                    "field": fld,
                    "preserved_value": old_val,
                    "reason": "field absent in incoming release",
                })
                continue

            if row.get(fld) != old_val:
                field_changes = True

        if preservation_log:
            result.preserved_values.extend(preservation_log)

        if field_changes:
            result.updated.append(updated_row)
            result.changes.append(
                RowChange(key=_pk_dict(pk, key_fields), change_type="updated",
                          old_value=old_row, new_value=updated_row,
                          preserved_fields=preservation_log)
            )
        elif preservation_log:
            result.changes.append(
                RowChange(key=_pk_dict(pk, key_fields), change_type="preserved",
                          old_value=old_row, new_value=updated_row,
                          preserved_fields=preservation_log)
            )

    for pk, row in current_index.items():
        if pk in new_index:
            continue

        if source is not None:
            row_source = row.get("source")
            if row_source is not None and row_source != source:
                continue

        result.quarantined.append(row)
        result.changes.append(
            RowChange(key=_pk_dict(pk, key_fields), change_type="quarantined", old_value=row)
        )

    return result


# ---------------------------------------------------------------------------
# apply_diff
# ---------------------------------------------------------------------------

def apply_diff(
    existing: List[Dict[str, Any]],
    diff: DiffResult,
    strategy: ResolutionStrategy,
    anomaly_threshold: float = 0.5,
    key_fields: Tuple[str, ...] = DEFAULT_KEY_FIELDS,
) -> ApplyResult:
    """Apply a DiffResult to the current dataset."""

    if diff.change_fraction > anomaly_threshold:
        raise AnomalousChangeError(diff.change_fraction, anomaly_threshold)

    if strategy == ResolutionStrategy.ABORT:
        return ApplyResult(dataset=list(existing))

    current_index: Dict[Tuple[str, ...], Dict[str, Any]] = {
        _pk(r, key_fields): r for r in existing
    }

    archived: List[Dict[str, Any]] = []
    manifest_entries: List[Dict[str, Any]] = []

    for row in diff.updated:
        current_index[_pk(row, key_fields)] = row

    for row in diff.added:
        current_index[_pk(row, key_fields)] = row

    if strategy == ResolutionStrategy.DELETE_QUARANTINE:
        for row in diff.quarantined:
            pk = _pk(row, key_fields)
            current_index.pop(pk, None)
            archived.append(row)
            manifest_entries.append({
                "type": "delete_quarantine",
                **_pk_dict(pk, key_fields),
                "resolution": "delete_quarantine",
            })

    elif strategy == ResolutionStrategy.RECOVER_QUARANTINE:
        for row in diff.quarantined:
            pk = _pk(row, key_fields)
            manifest_entries.append({
                "type": "recover_quarantine",
                **_pk_dict(pk, key_fields),
                "resolution": "recover_quarantine",
            })

    for entry in diff.preserved_values:
        manifest_entries.append(entry)

    return ApplyResult(
        dataset=list(current_index.values()),
        archived=archived,
        rows_removed=len(archived),
        manifest_entries=manifest_entries,
    )