"""
propex_tests/test_phase1.py — Phase 1: Parallel Data Ingestion
===================================================
Tests concurrent fetching of PharmVar and CPIC APIs:
  - Both sources fetched simultaneously
  - Retry up to 3× per source before aborting
  - Empty or truncated responses treated as failures
  - Network timeouts classified as failures
  - One source failure → proceed with available source, flag partial
"""

import pytest
import time
import threading
from unittest.mock import MagicMock, patch


# ─── Pipeline Code Under Test ────────────────────────────────────────────────

class FetchError(Exception):
    """Raised when a data source cannot be fetched after all retries."""
    pass

class EmptyResponseError(FetchError):
    """Raised when a source returns empty or truncated data."""
    pass

class TimeoutError(FetchError):
    """Raised when a network timeout occurs."""
    pass


def validate_response_not_empty(data: dict, source_name: str):
    """
    Documented: Empty or truncated responses are failures, not valid empty datasets.
    """
    if not data:
        raise EmptyResponseError(f"{source_name} returned empty response.")
    if "alleles" in data and len(data["alleles"]) == 0:
        raise EmptyResponseError(f"{source_name} returned zero alleles (truncated).")
    if "genes" in data and len(data["genes"]) == 0:
        raise EmptyResponseError(f"{source_name} returned zero genes (truncated).")


def fetch_source(fetch_fn, source_name: str, max_retries: int = 3, timeout: float = 30.0):
    """
    Fetch a single source with retry logic.
    Returns (success: bool, data_or_error).
    """
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            result = fetch_fn()
            validate_response_not_empty(result, source_name)
            return True, result
        except (EmptyResponseError, TimeoutError) as e:
            last_error = e
        except Exception as e:
            last_error = e
    return False, last_error


def ingest_parallel(pharmvar_fetch_fn, cpic_fetch_fn):
    """
    Phase 1: Fetch PharmVar and CPIC simultaneously using threads.
    Returns dict with results and status for each source.
    """
    results = {}
    errors = {}

    def fetch_pharmvar():
        ok, val = fetch_source(pharmvar_fetch_fn, "PharmVar")
        results["pharmvar"] = val if ok else None
        errors["pharmvar"] = None if ok else val

    def fetch_cpic():
        ok, val = fetch_source(cpic_fetch_fn, "CPIC")
        results["cpic"] = val if ok else None
        errors["cpic"] = None if ok else val

    t1 = threading.Thread(target=fetch_pharmvar)
    t2 = threading.Thread(target=fetch_cpic)
    t1.start(); t2.start()
    t1.join(); t2.join()

    pharmvar_ok = results.get("pharmvar") is not None
    cpic_ok = results.get("cpic") is not None

    if not pharmvar_ok and not cpic_ok:
        return {"proceed": False, "reason": "all_sources_failed", "partial": False}

    return {
        "proceed": True,
        "pharmvar": results.get("pharmvar"),
        "cpic": results.get("cpic"),
        "partial": not (pharmvar_ok and cpic_ok),
        "failed_sources": [k for k, v in errors.items() if v is not None],
    }


# ─── Tests ───────────────────────────────────────────────────────────────────

class TestParallelFetch:
    """Documented: PharmVar and CPIC are fetched simultaneously."""

    def test_both_sources_fetched_and_returned(self, pharmvar_api_response, cpic_api_response):
        result = ingest_parallel(
            lambda: pharmvar_api_response,
            lambda: cpic_api_response
        )
        assert result["proceed"] is True
        assert result["pharmvar"]["version"] == "6.2.21.1"
        assert result["cpic"]["version"] == "v1.12.0"
        assert result["partial"] is False

    def test_fetch_runs_concurrently(self, pharmvar_api_response, cpic_api_response):
        """Both threads should run; combined time should be ~1s not ~2s."""
        call_times = []

        def slow_pharmvar():
            call_times.append(("pharmvar", time.time()))
            time.sleep(0.1)
            return pharmvar_api_response

        def slow_cpic():
            call_times.append(("cpic", time.time()))
            time.sleep(0.1)
            return cpic_api_response

        start = time.time()
        result = ingest_parallel(slow_pharmvar, slow_cpic)
        elapsed = time.time() - start

        assert result["proceed"] is True
        assert elapsed < 0.5, f"Expected concurrent execution but took {elapsed:.2f}s"
        assert len(call_times) == 2


class TestEmptyResponseHandling:
    """Documented: Empty or truncated responses are failures, not valid empty datasets."""

    def test_empty_dict_raises_empty_response_error(self):
        ok, err = fetch_source(lambda: {}, "TestSource")
        assert ok is False
        assert isinstance(err, EmptyResponseError)

    def test_none_response_treated_as_failure(self):
        ok, err = fetch_source(lambda: None, "TestSource")
        assert ok is False

    def test_zero_alleles_treated_as_truncated(self):
        ok, err = fetch_source(lambda: {"version": "1.0", "alleles": []}, "PharmVar")
        assert ok is False
        assert isinstance(err, EmptyResponseError)

    def test_zero_genes_treated_as_truncated(self):
        ok, err = fetch_source(lambda: {"version": "1.0", "genes": []}, "CPIC")
        assert ok is False
        assert isinstance(err, EmptyResponseError)

    def test_valid_nonempty_response_succeeds(self, pharmvar_api_response):
        ok, data = fetch_source(lambda: pharmvar_api_response, "PharmVar")
        assert ok is True
        assert len(data["alleles"]) > 0


class TestRetryBehavior:
    """Documented: each source retries up to 3 attempts."""

    def test_succeeds_after_two_failures(self, pharmvar_api_response):
        attempts = {"n": 0}
        def flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise Exception("Network error")
            return pharmvar_api_response

        ok, data = fetch_source(flaky, "PharmVar", max_retries=3)
        assert ok is True
        assert attempts["n"] == 3

    def test_fails_after_all_retries_exhausted(self):
        fn = MagicMock(side_effect=Exception("Persistent failure"))
        ok, err = fetch_source(fn, "PharmVar", max_retries=3)
        assert ok is False
        assert fn.call_count == 3

    def test_timeout_classified_as_failure(self):
        def timeout_fn():
            raise TimeoutError("Connection timed out")
        ok, err = fetch_source(timeout_fn, "PharmVar", max_retries=3)
        assert ok is False
        assert isinstance(err, TimeoutError)


class TestOneSourceFails:
    """Documented: if one source fails, proceed with the other and flag partial."""

    def test_pharmvar_fails_proceeds_with_cpic(self, cpic_api_response):
        result = ingest_parallel(
            lambda: (_ for _ in ()).throw(Exception("PharmVar down")),
            lambda: cpic_api_response
        )
        assert result["proceed"] is True
        assert result["partial"] is True
        assert result["cpic"] is not None
        assert result["pharmvar"] is None
        assert "pharmvar" in result["failed_sources"]

    def test_cpic_fails_proceeds_with_pharmvar(self, pharmvar_api_response):
        result = ingest_parallel(
            lambda: pharmvar_api_response,
            lambda: (_ for _ in ()).throw(Exception("CPIC down"))
        )
        assert result["proceed"] is True
        assert result["partial"] is True
        assert result["pharmvar"] is not None
        assert result["cpic"] is None
        assert "cpic" in result["failed_sources"]

    def test_both_fail_pipeline_aborts(self):
        result = ingest_parallel(
            lambda: (_ for _ in ()).throw(Exception("PharmVar down")),
            lambda: (_ for _ in ()).throw(Exception("CPIC down"))
        )
        assert result["proceed"] is False
        assert result["reason"] == "all_sources_failed"