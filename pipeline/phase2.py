"""
pipeline/phase2.py — Schema Validation & Data Normalization
"""
from __future__ import annotations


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
    "types": {"gene": str, "star_allele": str, "activity_score": str, "function": str}
}

CPIC_SCHEMA = {
    "required_fields": ["gene", "star_allele", "phenotype", "diplotype"],
    "types": {"gene": str, "star_allele": str, "phenotype": str, "diplotype": str}
}


def validate_record(record, schema, source_name, index):
    for field in schema["required_fields"]:
        val = record.get(field)
        missing = (val is None) or (field in ("gene", "star_allele") and not str(val).strip())
        if missing:
            if field in ("gene", "star_allele"):
                raise PrimaryKeyError(
                    f"{source_name} record #{index}: primary key '{field}' is null/empty."
                )
            raise SchemaValidationError(
                f"{source_name} record #{index}: required field '{field}' is missing."
            )
        expected_type = schema["types"].get(field)
        if expected_type and not isinstance(record[field], expected_type):
            raise SchemaValidationError(
                f"{source_name} record #{index}: field '{field}' expected "
                f"{expected_type.__name__}, got {type(record[field]).__name__}."
            )


def enforce_utf8(value, field, record_index):
    try:
        value.encode("utf-8").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError) as e:
        raise EncodingError(
            f"Record #{record_index}, field '{field}': UTF-8 encoding error: {e}"
        )


def check_duplicate_keys(records, source_name):
    seen = {}
    for i, record in enumerate(records):
        key = (record.get("gene"), record.get("star_allele"))
        if key in seen:
            raise DuplicateKeyError(
                f"{source_name}: duplicate primary key {key} at records "
                f"#{seen[key]} and #{i}."
            )
        seen[key] = i


def validate_source(records, schema, source_name):
    check_duplicate_keys(records, source_name)
    for i, record in enumerate(records):
        validate_record(record, schema, source_name, i)
        for field, value in record.items():
            if isinstance(value, str):
                enforce_utf8(value, field, i)


def run_phase2_validation(pharmvar_records, cpic_records, github_issue_fn=None):
    try:
        validate_source(pharmvar_records, PHARMVAR_SCHEMA, "PharmVar")
        validate_source(cpic_records, CPIC_SCHEMA, "CPIC")
    except SchemaValidationError as exc:
        if github_issue_fn:
            github_issue_fn(str(exc))
        raise