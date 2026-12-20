"""
propex_tests/test_phase2.py — Phase 2: Schema Validation & Data Normalization
================================================================
Tests all documented validation rules:
  - API responses validated against predefined schemas
  - Missing required fields → abort
  - Wrong data types → abort
  - Null/missing primary key (Gene, StarAllele) → abort
  - UTF-8 encoding enforced; undecodable characters → abort
  - Duplicate primary key conflicts → log + abort
  - On failure: GitHub Issue created (mocked)
  - On success: data normalized and merged on Gene + StarAllele
"""

import pytest
from unittest.mock import MagicMock, patch


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

class SchemaValidationError(Exception):
    pass

class PrimaryKeyError(SchemaValidationError):
    pass

class EncodingError(SchemaValidationError):
    pass

class DuplicateKeyError(SchemaValidationError):
    pass


PHARMVAR_SCHEMA = {
    "required_fields": ["gene", "star_allele", "activity_score", "function"],
    "types": {
        "gene": str,
        "star_allele": str,
        "activity_score": str,
        "function": str,
    }
}

CPIC_SCHEMA = {
    "required_fields": ["gene", "star_allele", "phenotype", "diplotype"],
    "types": {
        "gene": str,
        "star_allele": str,
        "phenotype": str,
        "diplotype": str,
    }
}


def validate_record(record: dict, schema: dict, source_name: str, index: int):
    """Validate a single record against a schema."""
    for field in schema["required_fields"]:
        if field not in record or record[field] is None:
            if field in ("gene", "star_allele"):
                raise PrimaryKeyError(
                    f"{source_name} record #{index}: primary key '{field}' is null/missing."
                )
            raise SchemaValidationError(
                f"{source_name} record #{index}: required field '{field}' is missing."
            )
        expected_type = schema["types"].get(field)
        if expected_type and not isinstance(record[field], expected_type):
            raise SchemaValidationError(
                f"{source_name} record #{index}: field '{field}' expected {expected_type.__name__}, "
                f"got {type(record[field]).__name__}."
            )


def enforce_utf8(value: str, field: str, record_index: int):
    """Documented: encoding enforced as UTF-8; undecodable characters abort."""
    try:
        value.encode("utf-8").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError) as e:
        raise EncodingError(f"Record #{record_index}, field '{field}': UTF-8 encoding error: {e}")


def check_duplicate_keys(records: list, source_name: str):
    """Documented: duplicate primary key conflicts are logged + abort."""
    seen = {}
    for i, record in enumerate(records):
        key = (record.get("gene"), record.get("star_allele"))
        if key in seen:
            raise DuplicateKeyError(
                f"{source_name}: duplicate primary key {key} at records "
                f"#{seen[key]} and #{i}."
            )
        seen[key] = i


def validate_source(records: list, schema: dict, source_name: str):
    """Full validation pipeline for one source's records."""
    check_duplicate_keys(records, source_name)
    for i, record in enumerate(records):
        validate_record(record, schema, source_name, i)
        for field, value in record.items():
            if isinstance(value, str):
                enforce_utf8(value, field, i)


def normalize_and_merge(pharmvar_records: list, cpic_records: list) -> list:
    """
    Normalize and merge both sources on primary key: Gene + StarAllele.
    Returns a unified list of merged records.
    """
    merged = {}
    for r in pharmvar_records:
        key = (r["gene"], r["star_allele"])
        merged[key] = dict(r)
    for r in cpic_records:
        key = (r["gene"], r["star_allele"])
        if key in merged:
            merged[key].update(r)
        else:
            merged[key] = dict(r)
    return list(merged.values())


def run_phase2(pharmvar_records, cpic_records, github_issue_fn=None):
    """
    Phase 2 entry point.
    Returns {'proceed': True, 'merged': [...]} or {'proceed': False, 'reason': ...}
    Calls github_issue_fn(details) if provided and validation fails.
    """
    try:
        validate_source(pharmvar_records, PHARMVAR_SCHEMA, "PharmVar")
        validate_source(cpic_records, CPIC_SCHEMA, "CPIC")
    except SchemaValidationError as e:
        if github_issue_fn:
            github_issue_fn(str(e))
        return {"proceed": False, "reason": str(e)}

    merged = normalize_and_merge(pharmvar_records, cpic_records)
    return {"proceed": True, "merged": merged}


# ─── Tests ───────────────────────────────────────────────────────────────────

class TestSchemaValidation:
    """Documented: responses validated against predefined schemas."""

    def test_valid_pharmvar_records_pass(self, pharmvar_api_response):
        result = run_phase2(pharmvar_api_response["alleles"], [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is True

    def test_missing_required_field_aborts(self):
        bad_records = [{"gene": "CYP2D6", "star_allele": "*1", "activity_score": "1.0"}]  # missing 'function'
        result = run_phase2(bad_records, [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is False
        assert "function" in result["reason"]

    def test_wrong_data_type_aborts(self):
        bad_records = [
            {"gene": "CYP2D6", "star_allele": "*1", "activity_score": 1.0, "function": "Normal"}  # score should be str
        ]
        result = run_phase2(bad_records, [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is False
        assert "activity_score" in result["reason"]


class TestPrimaryKeyValidation:
    """Documented: null/missing Gene or StarAllele → immediate abort."""

    def test_null_gene_aborts(self):
        bad = [{"gene": None, "star_allele": "*1", "activity_score": "1.0", "function": "Normal"}]
        result = run_phase2(bad, [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is False
        assert "gene" in result["reason"]

    def test_missing_star_allele_aborts(self):
        bad = [{"gene": "CYP2D6", "activity_score": "1.0", "function": "Normal"}]  # no star_allele
        result = run_phase2(bad, [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is False
        assert "star_allele" in result["reason"]


class TestEncodingEnforcement:
    """Documented: UTF-8 enforced at ingestion; undecodable characters → abort."""

    def test_valid_utf8_passes(self):
        enforce_utf8("Normal Function", "function", 0)  # should not raise

    def test_surrogate_characters_raise_encoding_error(self):
        # Surrogates are invalid in UTF-8 strings
        surrogate_str = "caf\udce9"  # invalid surrogate
        with pytest.raises(EncodingError):
            enforce_utf8(surrogate_str, "function", 0)


class TestDuplicateKeyDetection:
    """Documented: duplicate primary key conflicts are logged + abort."""

    def test_duplicate_primary_key_aborts(self):
        records_with_dupe = [
            {"gene": "CYP2D6", "star_allele": "*1", "activity_score": "1.0", "function": "Normal"},
            {"gene": "CYP2D6", "star_allele": "*1", "activity_score": "0.5", "function": "Decreased"},  # same key!
        ]
        result = run_phase2(records_with_dupe, [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"}
        ])
        assert result["proceed"] is False
        assert "duplicate" in result["reason"].lower()

    def test_unique_keys_pass(self, pharmvar_api_response, cpic_api_response):
        result = run_phase2(pharmvar_api_response["alleles"], cpic_api_response["genes"])
        assert result["proceed"] is True


class TestGitHubIssueOnFailure:
    """Documented: GitHub Issue created automatically on schema failure."""

    def test_github_issue_called_on_validation_failure(self):
        mock_issue = MagicMock()
        bad = [{"gene": None, "star_allele": "*1", "activity_score": "1.0", "function": "Normal"}]
        run_phase2(bad, [], github_issue_fn=mock_issue)
        mock_issue.assert_called_once()
        assert "gene" in mock_issue.call_args[0][0].lower()

    def test_github_issue_not_called_on_success(self, pharmvar_api_response, cpic_api_response):
        mock_issue = MagicMock()
        run_phase2(pharmvar_api_response["alleles"], cpic_api_response["genes"], github_issue_fn=mock_issue)
        mock_issue.assert_not_called()


class TestNormalizationAndMerge:
    """Documented: data normalized and merged on primary key Gene + StarAllele."""

    def test_records_merged_on_primary_key(self, pharmvar_api_response, cpic_api_response):
        result = run_phase2(pharmvar_api_response["alleles"], cpic_api_response["genes"])
        assert result["proceed"] is True
        # CYP2D6 *1 should have fields from both sources
        cyp2d6_star1 = next(r for r in result["merged"] if r["gene"] == "CYP2D6" and r["star_allele"] == "*1")
        assert "activity_score" in cyp2d6_star1   # from PharmVar
        assert "phenotype" in cyp2d6_star1          # from CPIC

    def test_cpic_only_record_included(self):
        pharmvar = [{"gene": "CYP2D6", "star_allele": "*1", "activity_score": "1.0", "function": "Normal"}]
        cpic = [
            {"gene": "CYP2D6", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"},
            {"gene": "CYP3A5", "star_allele": "*1", "phenotype": "Normal Metabolizer", "diplotype": "*1/*1"},  # CPIC-only
        ]
        result = run_phase2(pharmvar, cpic)
        assert result["proceed"] is True
        genes = [(r["gene"], r["star_allele"]) for r in result["merged"]]
        assert ("CYP3A5", "*1") in genes

    def test_merged_row_count_correct(self, pharmvar_api_response, cpic_api_response):
        result = run_phase2(pharmvar_api_response["alleles"], cpic_api_response["genes"])
        # 3 unique gene+allele combos across both sources
        assert len(result["merged"]) == 4  # CYP2D6*1, CYP2D6*4, CYP2C19*1 (pharmvar-only), CYP3A5*1 (cpic-only)