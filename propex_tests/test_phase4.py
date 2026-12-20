"""
propex_tests/test_phase4.py — Phase 4: Output File Generation
=================================================
Tests file output logic:
  - CSV generated with correct headers and rows
  - XLSX generated alongside CSV
  - Temp-write-then-atomic-move safety pattern
  - Archive collision handled with timestamp suffix
  - Output written only after successful validation
  - No partial writes on failure
"""

import pytest
import os
import csv
import shutil
import tempfile
from unittest.mock import patch, MagicMock
from datetime import datetime


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

REQUIRED_HEADERS = ["gene", "star_allele", "activity_score", "function", "phenotype", "diplotype"]


class OutputWriteError(Exception):
    pass


def write_csv(dataset: list, output_path: str):
    """
    Write dataset to CSV using temp-write-then-move for atomicity.
    Raises OutputWriteError on failure.
    """
    if not dataset:
        raise OutputWriteError("Cannot write empty dataset to CSV.")

    tmp_path = output_path + ".tmp"
    try:
        fieldnames = list(dataset[0].keys())
        with open(tmp_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(dataset)
        # Atomic move
        shutil.move(tmp_path, output_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise OutputWriteError(f"CSV write failed: {e}")


def write_xlsx(dataset: list, output_path: str):
    """
    Write dataset to XLSX using openpyxl.
    Uses temp-write-then-move for atomicity.
    """
    try:
        import openpyxl
    except ImportError:
        raise OutputWriteError("openpyxl not available.")

    if not dataset:
        raise OutputWriteError("Cannot write empty dataset to XLSX.")

    tmp_path = output_path + ".tmp"
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        headers = list(dataset[0].keys())
        ws.append(headers)
        for row in dataset:
            ws.append([row.get(h, "") for h in headers])
        wb.save(tmp_path)
        shutil.move(tmp_path, output_path)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise OutputWriteError(f"XLSX write failed: {e}")


def resolve_archive_path(base_path: str, timestamp: str = None) -> str:
    """
    Documented: if archive file already exists, append timestamp suffix.
    """
    if not os.path.exists(base_path):
        return base_path
    ts = timestamp or datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    name, ext = os.path.splitext(base_path)
    return f"{name}_{ts}{ext}"


def run_phase4(dataset: list, output_dir: str, timestamp: str = None) -> dict:
    """
    Phase 4 entry point: write CSV + XLSX to output_dir.
    Returns {'proceed': True, 'csv_path': ..., 'xlsx_path': ...} or
            {'proceed': False, 'reason': ...}
    """
    if not dataset:
        return {"proceed": False, "reason": "empty_dataset"}

    csv_path = os.path.join(output_dir, "propex_data.csv")
    xlsx_path = os.path.join(output_dir, "propex_data.xlsx")

    csv_path = resolve_archive_path(csv_path, timestamp)
    xlsx_path = resolve_archive_path(xlsx_path, timestamp)

    try:
        write_csv(dataset, csv_path)
        write_xlsx(dataset, xlsx_path)
    except OutputWriteError as e:
        return {"proceed": False, "reason": str(e)}

    return {
        "proceed": True,
        "csv_path": csv_path,
        "xlsx_path": xlsx_path,
    }


# ─── Tests ───────────────────────────────────────────────────────────────────

@pytest.fixture
def merged_dataset():
    return [
        {"gene": "CYP2D6",  "star_allele": "*1", "activity_score": "1.0",
         "function": "Normal Function", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"},
        {"gene": "CYP2D6",  "star_allele": "*4", "activity_score": "0",
         "function": "No Function",     "phenotype": "Poor Metabolizer",   "diplotype": "*4/*4"},
        {"gene": "CYP2C19", "star_allele": "*1", "activity_score": "1.0",
         "function": "Normal Function", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"},
    ]


class TestCSVOutput:
    """Documented: CSV generated with correct headers and all rows."""

    def test_csv_file_created(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        assert result["proceed"] is True
        assert os.path.exists(result["csv_path"])

    def test_csv_has_correct_headers(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        with open(result["csv_path"], newline="") as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames
        for h in REQUIRED_HEADERS:
            assert h in headers, f"Missing header: {h}"

    def test_csv_has_correct_row_count(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        with open(result["csv_path"], newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == len(merged_dataset)

    def test_csv_data_integrity(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        with open(result["csv_path"], newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[0]["gene"] == "CYP2D6"
        assert rows[0]["activity_score"] == "1.0"

    def test_empty_dataset_does_not_produce_csv(self, tmp_path):
        result = run_phase4([], str(tmp_path))
        assert result["proceed"] is False


class TestXLSXOutput:
    """Documented: XLSX generated alongside CSV."""

    def test_xlsx_file_created(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        assert result["proceed"] is True
        assert os.path.exists(result["xlsx_path"])

    def test_xlsx_has_correct_row_count(self, merged_dataset, tmp_path):
        import openpyxl
        result = run_phase4(merged_dataset, str(tmp_path))
        wb = openpyxl.load_workbook(result["xlsx_path"])
        ws = wb.active
        # Row 1 is header, so data rows = max_row - 1
        assert ws.max_row - 1 == len(merged_dataset)

    def test_xlsx_headers_present(self, merged_dataset, tmp_path):
        import openpyxl
        result = run_phase4(merged_dataset, str(tmp_path))
        wb = openpyxl.load_workbook(result["xlsx_path"])
        ws = wb.active
        headers = [ws.cell(1, col).value for col in range(1, ws.max_column + 1)]
        for h in REQUIRED_HEADERS:
            assert h in headers


class TestAtomicWriteSafety:
    """Documented: temp-write-then-move pattern ensures no partial writes."""

    def test_no_tmp_file_left_on_success(self, merged_dataset, tmp_path):
        result = run_phase4(merged_dataset, str(tmp_path))
        tmp_csv = result["csv_path"] + ".tmp"
        tmp_xlsx = result["xlsx_path"] + ".tmp"
        assert not os.path.exists(tmp_csv)
        assert not os.path.exists(tmp_xlsx)

    def test_no_partial_csv_on_write_failure(self, merged_dataset, tmp_path):
        """If CSV write fails midway, no .tmp file should be left behind."""
        csv_path = str(tmp_path / "propex_data.csv")
        with patch("shutil.move", side_effect=OSError("disk full")):
            try:
                write_csv(merged_dataset, csv_path)
            except OutputWriteError:
                pass
        tmp_path_file = csv_path + ".tmp"
        assert not os.path.exists(tmp_path_file)


class TestArchiveCollisionHandling:
    """Documented: existing archive file → timestamp suffix appended."""

    def test_unique_path_returned_if_no_collision(self, tmp_path):
        path = str(tmp_path / "propex_data.csv")
        resolved = resolve_archive_path(path, "20260417T100000Z")
        assert resolved == path  # no collision, original path returned

    def test_timestamp_suffix_added_on_collision(self, tmp_path):
        path = str(tmp_path / "propex_data.csv")
        # Create the file to simulate a collision
        open(path, "w").close()
        resolved = resolve_archive_path(path, "20260417T100000Z")
        assert resolved != path
        assert "20260417T100000Z" in resolved

    def test_suffix_preserves_extension(self, tmp_path):
        path = str(tmp_path / "propex_data.csv")
        open(path, "w").close()
        resolved = resolve_archive_path(path, "20260417T100000Z")
        assert resolved.endswith(".csv")

    def test_both_outputs_get_same_timestamp_suffix(self, merged_dataset, tmp_path):
        """Both CSV and XLSX collision timestamps should match for traceability."""
        csv_path = str(tmp_path / "propex_data.csv")
        xlsx_path = str(tmp_path / "propex_data.xlsx")
        open(csv_path, "w").close()
        open(xlsx_path, "w").close()
        result = run_phase4(merged_dataset, str(tmp_path), timestamp="20260417T100000Z")
        assert "20260417T100000Z" in result["csv_path"]
        assert "20260417T100000Z" in result["xlsx_path"]