import pytest
import json


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

@pytest.fixture
def valid_manifest(tmp_path):
    manifest = {
        "pharmvar_version": "6.2.20.0",
        "cpic_version": "v1.11.0",
        "run_id": "test-run-001",
        "status": "completed"
    }
    manifest_file = tmp_path / "run_manifest.json"
    manifest_file.write_text(json.dumps(manifest))
    return str(manifest_file)


# ---------------------------------------------------------------------------
# Raw API responses (as returned by the APIs, before validation/merge)
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_cpic_response():
    return [
        {"gene": "CYP2D6", "allele": "*1", "function": "Normal", "source": "cpic"},
        {"gene": "CYP2D6", "allele": "*4", "function": "No function", "source": "cpic"},
    ]


@pytest.fixture
def sample_pharmvar_response():
    return [
        {"gene": "CYP2D6", "haplotype": "*1", "activity": "1.0", "source": "pharmvar"},
        {"gene": "CYP2D6", "haplotype": "*4", "activity": "0.0", "source": "pharmvar"},
    ]


@pytest.fixture
def empty_response():
    return []


# ---------------------------------------------------------------------------
# Normalised API responses (field names match the merged dataset schema)
# ---------------------------------------------------------------------------

@pytest.fixture
def pharmvar_api_response():
    """
    Simulates a PharmVar API response after field normalisation.
    Contains CYP2D6 *1 and *4 — matches existing_dataset exactly,
    so by default no diff is produced unless tests mutate this fixture.
    Does NOT contain *99, so *99 in existing_dataset will be quarantined.
    """
    return {
        "version": "6.2.21.1",
        "alleles": [
            {
                "gene": "CYP2D6",
                "star_allele": "*1",
                "activity_score": "1.0",
                "function": "Normal Function",
            },
            {
                "gene": "CYP2D6",
                "star_allele": "*4",
                "activity_score": "0.0",
                "function": "No Function",
            },
            {
                "gene": "CYP2C19",
                "star_allele": "*1",
                "activity_score": "1.0",
                "function": "Normal Function",
            },
        ],
    }


@pytest.fixture
def cpic_api_response():
    """
    Simulates a CPIC API response after field normalisation.
    """
    return {
        "version": "v1.12.0",
        "genes": [
            {
                "gene": "CYP2D6",
                "star_allele": "*1",
                "phenotype": "Normal Metabolizer",
                "diplotype": "*1/*1",
            },
            {
                "gene": "CYP2D6",
                "star_allele": "*4",
                "phenotype": "Poor Metabolizer",
                "diplotype": "*4/*4",
            },
            {
                "gene": "CYP3A5",
                "star_allele": "*1",
                "phenotype": "Normal Metabolizer",
                "diplotype": "*1/*1",
            },
        ],
    }


# ---------------------------------------------------------------------------
# existing_dataset  (the on-disk merged dataset the pipeline reads at startup)
#
# Deliberately includes CYP2D6 *99 which is absent from pharmvar_api_response
# so that quarantine tests have a predictable row to work with.
# ---------------------------------------------------------------------------

@pytest.fixture
def existing_dataset():
    return [
        {
            "gene": "CYP2D6",
            "star_allele": "*1",
            "activity_score": "1.0",
            "function": "Normal Function",
            "phenotype": "Normal Metabolizer",
        },
        {
            "gene": "CYP2D6",
            "star_allele": "*4",
            "activity_score": "0.0",
            "function": "No Function",
            "phenotype": "Poor Metabolizer",
        },
        # *99 is intentionally absent from pharmvar_api_response — will be quarantined
        {
            "gene": "CYP2D6",
            "star_allele": "*99",
            "activity_score": "0.0",
            "function": "No Function",
            "phenotype": "Poor Metabolizer",
        },
        {
            "gene": "CYP2C19",
            "star_allele": "*1",
            "activity_score": "1.0",
            "function": "Normal Function",
            "phenotype": "Normal Metabolizer",
        },
    ]


# ---------------------------------------------------------------------------
# current_dataset  (alias used by non-phase3 tests that predate the rename)
# ---------------------------------------------------------------------------

@pytest.fixture
def current_dataset():
    return [
        {
            "gene": "CYP2D6",
            "star_allele": "*1",
            "activity_score": "1.0",
            "function": "Normal Function",
            "phenotype": "Normal Metabolizer",
        },
        {
            "gene": "CYP2D6",
            "star_allele": "*4",
            "activity_score": "0.0",
            "function": "No Function",
            "phenotype": "Poor Metabolizer",
        },
    ]


# ---------------------------------------------------------------------------
# pharmvar_response_partial_fields
#
# Used by source-aware preservation tests.
# CYP2D6 *4 is present but is missing 'activity_score' — the old value
# from existing_dataset should be retained, not dropped.
# *99 is absent (as in the normal response) so quarantine logic still fires.
# ---------------------------------------------------------------------------

@pytest.fixture
def pharmvar_response_partial_fields():
    return {
        "version": "6.2.21.1",
        "alleles": [
            {
                "gene": "CYP2D6",
                "star_allele": "*1",
                "activity_score": "1.0",
                "function": "Normal Function",
            },
            {
                # activity_score deliberately omitted — absence ≠ deletion
                "gene": "CYP2D6",
                "star_allele": "*4",
                "function": "No Function",
            },
            {
                "gene": "CYP2C19",
                "star_allele": "*1",
                "activity_score": "1.0",
                "function": "Normal Function",
            },
        ],
    }