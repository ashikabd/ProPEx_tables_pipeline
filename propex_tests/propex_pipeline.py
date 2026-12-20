"""
propex_tests/propex_pipeline.py
================================
ProPEx Database Automation Pipeline

Confirmed working endpoints (Postman probe 2026-05-24):
  PharmVar  GET /genes/list          → list of symbol strings
            GET /genes/{symbol}      → gene dict with embedded alleles[]
  CPIC      GET /v1/gene             → gene metadata
            GET /v1/allele           → allele function / activity score
            GET /v1/diplotype        → diplotype → phenotype view
            GET /v1/gene_result      → phenotype priority rows

Confirmed PharmVar allele fields: alleleName, coreAllele, function,
  activityScore, alleleType, variants[]{hgvs, referenceCollections, position}

Confirmed CPIC fields (from live Postman probes):
  gene:        symbol, chr (e.g. "chr22"), lookupmethod — NO coordinate fields
  allele:      genesymbol, name, clinicalfunctionalstatus, activityscore, isreference
  diplotype:   genesymbol, diplotype, generesult
  gene_result: genesymbol, result, ehrpriority
  pair_view:   genesymbol (for Target flag)
  Coordinates: gene-level GRCh37/GRCh38 regions come only from ClinVar's
               variant-coordinate span approximation (see
               fetch_clinvar_gene_regions) — no NCBI Gene/dbSNP source is
               used anywhere in this pipeline as of the 2026-08 data-source
               audit; see that changelog entry below.

Key fixes vs old pipeline:
  - referenceCollections is a LIST — must use isinstance/in-list check, not substring
  - alleleName may or may not include the gene prefix — handled both ways
  - sub-allele core vs tag distinction is now correct
  - CPIC allele function field tried in priority order (clinicalfunctionalstatus first)
  - All field lookups are exhaustive with safe .get() chains — no KeyError nulls
  - Debug dump available: PROPEX_DEBUG_GENE env var

Key fixes vs previous revision (2026-08 review):
  - SV keyword match no longer trips on negated phrases like "no structural
    variation identified" — dropped the bare "structural" catch, kept the
    specific keywords + the explicit "structural variation" phrase check.
  - Gene-prefix stripping (_star_allele_name / _is_ref_star) is now
    case-insensitive when detecting the prefix, so a differently-cased
    symbol from one of the two APIs doesn't leave the gene prefix stuck
    onto the star-allele key and silently break the PharmVar/CPIC join.
  - _is_ref_star now also matches CPIC's literal reference-allele naming
    convention ("Reference", "Normal", "Wild Type") used for genes that
    aren't star-allele nomenclature (e.g. CACNA1S, RYR1) — previously these
    genes' RefAllele/GRCh37Default/GRCh38Default were always N/A.
  - fetch_clinvar_gene_regions now trims coordinate outliers (top/bottom 5%)
    before taking the min/max span — previously a single mistagged ClinVar
    record (e.g. an overlapping/readthrough variant) could balloon a gene's
    "region" to tens of megabases of the wrong chromosome span.
  - ClinVar eutils calls now go through a shared rate-limited, retrying
    request helper instead of bare requests.get/post calls with no
    throttling or retry — avoids silent 429-driven data gaps.

Key change (2026-08 data-source audit):
  - Removed NCBI Gene esummary, NCBI dbSNP esummary, and the pypgx
    GitHub-hosted gene-table.csv as data sources. All four output tables
    are now sourced ONLY from PharmVar, CPIC, and ClinVar, with the local
    legacy/ folder as the sole N/A-patch fallback. Practical effect:
      * gene_table Strand is always N/A (no PharmVar/CPIC/ClinVar source
        exists for it) unless legacy/gene_table.csv supplies it.
      * gene_table GRCh37/38ExonStarts/Ends come only from CPIC's own gene
        fields when present; otherwise N/A unless legacy supplies them.
      * gene_table GRCh37Region/GRCh38Region come only from the ClinVar
        span approximation; otherwise N/A unless legacy supplies them.
      * allele_table GRCh37/38 Core/Tag for CPIC-only, rsID-named alleles
        (e.g. ABCG2's "rs2231142 reference (G)") now fall back to ClinVar's
        rsID cross-reference instead of NCBI dbSNP (see
        _clinvar_rsid_coords) — narrower coverage than dbSNP would give,
        since ClinVar only resolves rsIDs it has its own curated record
        for, but it keeps the lookup inside the PharmVar/CPIC/ClinVar-only
        source constraint.
  - Added a second, LOWER-CONFIDENCE ClinVar fallback tier
    (_clinvar_name_coords) for CPIC-only alleles with no rsID in their
    name at all — HGVS coding notation (CACNA1S's "c.3257G>A"), legacy
    protein shorthand (CFTR's "A1067T"), or legacy intronic "->" notation
    (CFTR's "2789+5G->A"). This is a free-text ClinVar variant-name search
    rather than a unique-identifier lookup, so it can in principle match
    the wrong record. A CoordinateConfidence column was briefly added to
    tag each row's coordinate provenance ("PharmVar", "ClinVar (rsID
    match)", "ClinVar (name match — verify)") and threaded through the
    Phase 3 diff/apply round-trip, but was REMOVED by request — allele_table
    is back to its original column set. The two-tier ClinVar fallback logic
    itself is unchanged and still fills coordinates in the same order; there
    is simply no per-row marker in the output distinguishing a PharmVar
    coordinate from an rsID match from a free-text name match. If precision
    matters, treat any allele_table coordinate for a CPIC-only, non-PharmVar
    allele as coming from ClinVar (either tier) rather than PharmVar.
  - _write_csv/_write_xlsx no longer double up ".tmp" suffixes.
  - Email recipients list no longer contains a stray "" when the env var
    is unset.
  - _validate_output counts logical CSV rows (csv.reader) instead of raw
    newlines, so an embedded newline in a quoted field can't produce a
    false validation failure.
  - Ref-allele selection logic (star-family match → isreference flag →
    activityscore=='1.0') is now a single shared helper instead of two
    near-duplicate implementations.
  - Patch-layer logging warns (not just info-logs) when a source produced
    zero patched cells despite having rows for genes already in the table
    — a silent 0 previously looked identical to "nothing needed patching".

  Debug dump available: PROPEX_DEBUG_GENE env var
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Optional

try:
    import requests
except ImportError:
    raise SystemExit("pip install requests")

try:
    import openpyxl
    _XLSX = True
except ImportError:
    _XLSX = False

# ── pipeline imports ──────────────────────────────────────────────────────────
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pipeline.checkpoint1 import (
    process_reviewer_response,
    check_timeout,
    build_manifest_entry,
    CheckpointStatus,
    TimeoutState,
)
from pipeline.phase3 import compute_diff, apply_diff, AnomalousChangeError, DiffResult
from pipeline.phase2 import run_phase2_validation, SchemaValidationError


# ── logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
log = logging.getLogger("ProPEx")

# ── constants ─────────────────────────────────────────────────────────────────
OUTPUT_DIR    = "propex_output"
MANIFEST_PATH = os.path.join(OUTPUT_DIR, "run_manifest.json")

PHARMVAR_BASE = "https://www.pharmvar.org/api-service"
CPIC_BASE     = "https://api.cpicpgx.org/v1"
NCBI_EUTILS   = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

NA = "N/A"

ALLELE_TABLE_COLS    = ["Gene", "StarAllele", "ActivityScore", "Function",
                         "GRCh37Core", "GRCh37Tag", "GRCh38Core", "GRCh38Tag", "SV"]
GENE_TABLE_COLS      = ["Gene", "Target", "Control", "Paralog", "Variants", "SV",
                         "PhenotypeMethod", "RefAllele", "GRCh37Default", "GRCh38Default",
                         "Strand", "GRCh37Region", "GRCh38Region",
                         "GRCh37ExonStarts", "GRCh37ExonEnds",
                         "GRCh38ExonStarts", "GRCh38ExonEnds"]
DIPLOTYPE_TABLE_COLS = ["Gene", "Diplotype", "Phenotype"]
PHENOTYPE_TABLE_COLS = ["Gene", "Phenotype", "Priority"]

def _normalize_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())

_GENE_TABLE_COL_LOOKUP   = {_normalize_col(c): c for c in GENE_TABLE_COLS}
_ALLELE_TABLE_COL_LOOKUP = {_normalize_col(c): c for c in ALLELE_TABLE_COLS}

# Known alternate spellings for the legacy/ CSV source, whose headers may
# not normalize onto our canonical names via _normalize_col alone (e.g.
# singular 'ExonStart' vs our plural 'ExonStarts', 'hg19'/'hg38' prefixes
# vs 'GRCh37'/'GRCh38'). Extend this if the legacy CSV's headers change.
_EXTERNAL_COL_ALIASES = {
    "grch37exonstart":  "grch37exonstarts",
    "grch37exonend":    "grch37exonends",
    "grch38exonstart":  "grch38exonstarts",
    "grch38exonend":    "grch38exonends",
    "hg19exonstarts":   "grch37exonstarts",
    "hg19exonends":     "grch37exonends",
    "hg38exonstarts":   "grch38exonstarts",
    "hg38exonends":     "grch38exonends",
    "refallele":        "refallele",
    "referenceallele":  "refallele",
}

def _remap_external_row(row: dict, col_lookup: dict) -> dict:
    """
    Remap an externally-sourced row's column names onto ProPEx's own schema,
    tolerating case/spacing/underscore differences (e.g. 'grch37_default'
    or 'GRCh37 Default' -> 'GRCh37Default'). Unrecognized columns are dropped.
    """
    remapped = {}
    for k, v in row.items():
        norm  = _normalize_col(k)
        norm  = _EXTERNAL_COL_ALIASES.get(norm, norm)
        canon = col_lookup.get(norm)
        if canon:
            remapped[canon] = v
    return remapped

# ══════════════════════════════════════════════════════════════════════════════
# HTTP HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _http_get(url: str, params: dict = None, retries: int = 3,
              timeout: int = 60) -> Any:
    """GET with retry + exponential back-off. Injects Api-Key for PharmVar."""
    headers = {"Accept": "application/json"}
    if url.startswith(PHARMVAR_BASE):
        key = os.environ.get("PHARMVAR_API_KEY", "")
        if key:
            headers["Api-Key"] = key
        else:
            log.warning("PHARMVAR_API_KEY not set — PharmVar requests may return 401")

    last = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 401:
                raise RuntimeError(f"[401] Unauthorised — check PHARMVAR_API_KEY: {url}")
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            last = exc
            log.warning("Attempt %d/%d failed for %s: %s", attempt, retries, url, exc)
            if attempt < retries:
                time.sleep(2 ** attempt)

    raise RuntimeError(f"All {retries} attempts failed for {url}: {last}")


def _cpic_paginate(endpoint: str, extra_params: dict = None,
                   page_size: int = 2000) -> list:
    """Paginate a CPIC PostgREST endpoint until all rows are collected."""
    url    = f"{CPIC_BASE}/{endpoint}"
    params = {"limit": page_size, "offset": 0}
    if extra_params:
        params.update(extra_params)

    rows = []
    while True:
        chunk = _http_get(url, params=params)
        if not isinstance(chunk, list):
            log.warning("Expected list from %s, got %s", url, type(chunk).__name__)
            break
        rows.extend(chunk)
        if len(chunk) < page_size:
            break
        params["offset"] += page_size

    return rows


# ── NCBI eutils: shared rate-limited, retrying request helper ─────────────────
# NCBI's unauthenticated eutils rate limit is ~3 req/sec. Every eutils caller
# in this module (ClinVar SV lookup, ClinVar region lookup) goes through this
# single choke point so none of them can individually burst past the limit or
# silently swallow a transient 429/5xx.
_EUTILS_MIN_INTERVAL = 0.34  # ~3 req/sec ceiling
_eutils_lock = threading.Lock()
_eutils_last_call = [0.0]


def _eutils_request(method: str, path: str, *, params: dict = None,
                     data: dict = None, retries: int = 4,
                     timeout: int = 30) -> dict:
    """
    Rate-limited, retrying wrapper around NCBI eutils GET/POST calls.
    Returns parsed JSON. Raises RuntimeError after exhausting retries.
    """
    url = f"{NCBI_EUTILS}/{path}"
    key = os.environ.get("NCBI_API_KEY", "")
    if key:
        if params is None:
            params = {}
        params.setdefault("api_key", key)
        if data is not None:
            data.setdefault("api_key", key)

    last_exc = None
    for attempt in range(1, retries + 1):
        with _eutils_lock:
            elapsed = time.monotonic() - _eutils_last_call[0]
            if elapsed < _EUTILS_MIN_INTERVAL:
                time.sleep(_EUTILS_MIN_INTERVAL - elapsed)
            _eutils_last_call[0] = time.monotonic()

        try:
            if method == "GET":
                r = requests.get(url, params=params, timeout=timeout)
            else:
                r = requests.post(
                    url, data=data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    timeout=timeout,
                )
            if r.status_code == 429:
                raise RuntimeError("429 rate-limited")
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(min(2 ** attempt, 20))

    raise RuntimeError(f"eutils {method} {path} failed after {retries} attempts: {last_exc}")


# ══════════════════════════════════════════════════════════════════════════════
# PHASE 0 — VERSION DETECTION
# ══════════════════════════════════════════════════════════════════════════════

def _normalize_version(v: str) -> tuple:
    if not v:
        return (0, 0, 0, 0)
    parts = re.findall(r"\d+", v)
    nums = [int(x) for x in parts[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)


def _is_newer(new: str, old: str) -> bool:
    return _normalize_version(new) > _normalize_version(old)


def _load_manifest() -> Optional[dict]:
    """Return manifest dict, {} on first run, None if corrupted."""
    if not os.path.exists(MANIFEST_PATH):
        return {}
    try:
        with open(MANIFEST_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        log.error("Manifest corrupted: %s", exc)
        return None


def fetch_pharmvar_version() -> Optional[str]:
    """
    Read the PharmVar version from the PharmCAT CHANGELOG on GitHub.
    PharmVar has no dedicated version endpoint.

    NOTE: this scrapes changelog prose with a regex and is inherently
    fragile — it breaks the moment PharmCAT rewords its changelog entries.
    Swap this out for a real PharmVar version endpoint the day one exists.
    """
    try:
        url = ("https://raw.githubusercontent.com/PharmGKB/PharmCAT"
               "/main/CHANGELOG.md")
        with urllib.request.urlopen(url, timeout=15) as r:
            body = r.read().decode("utf-8")
        m = re.search(
            r"update\s+(?:data\s+)?to\s+PharmVar\s+v?([0-9]+\.[0-9]+(?:\.[0-9]+)*)",
            body, re.IGNORECASE,
        )
        if m:
            return m.group(1)
    except Exception as exc:
        log.warning("PharmVar version fetch failed: %s", exc)
    return None


def fetch_cpic_version() -> Optional[str]:
    """Latest CPIC release from the GitHub releases atom feed."""
    try:
        url = "https://github.com/cpicpgx/cpic-data/releases.atom"
        with urllib.request.urlopen(url, timeout=15) as r:
            body = r.read().decode("utf-8")
        m = re.search(
            r"<title>Release notes.*?</title>.*?<title>(v[0-9][^<]+)</title>",
            body, re.DOTALL,
        )
        if m:
            return m.group(1).strip()
    except Exception as exc:
        log.warning("CPIC version fetch failed: %s", exc)
    return None


def run_phase0(force: bool = False) -> dict:
    log.info("═══ Phase 0: Version Detection ═══")
    manifest = _load_manifest()
    if manifest is None:
        return {"proceed": False, "reason": "corrupted_manifest"}

    last_pv = manifest.get("pharmvar_version")
    last_cp = manifest.get("cpic_version")
    log.info("  Last known  PharmVar=%s  CPIC=%s",
             last_pv or "(none)", last_cp or "(none)")

    pv_ver: Optional[str] = None
    cp_ver: Optional[str] = None

    def _get_pv():
        nonlocal pv_ver
        pv_ver = fetch_pharmvar_version()

    def _get_cp():
        nonlocal cp_ver
        cp_ver = fetch_cpic_version()

    t1 = threading.Thread(target=_get_pv)
    t2 = threading.Thread(target=_get_cp)
    t1.start(); t2.start()
    t1.join();  t2.join()

    if not pv_ver and not cp_ver:
        return {"proceed": False, "reason": "all_sources_failed"}

    pv_new = (not last_pv) or (pv_ver and _is_newer(pv_ver, last_pv))
    cp_new = (not last_cp) or (cp_ver and _is_newer(cp_ver, last_cp))

    if not pv_new and not cp_new and not force:
        log.info("  Versions unchanged. Use --force to run anyway.")
        return {"proceed": False, "reason": "no_new_versions"}

    log.info("  PharmVar %s (%s)  |  CPIC %s (%s)",
             pv_ver, "NEW" if pv_new else "same",
             cp_ver, "NEW" if cp_new else "same")

    return {
        "proceed":          True,
        "pharmvar_version": pv_ver or last_pv or "unknown",
        "cpic_version":     cp_ver or last_cp or "unknown",
    }


# ══════════════════════════════════════════════════════════════════════════════
# NC_ ACCESSION → CHROMOSOME MAP
# ══════════════════════════════════════════════════════════════════════════════

_NC_TO_CHR_37 = {
    "NC_000001.10":"1","NC_000002.11":"2","NC_000003.11":"3","NC_000004.11":"4",
    "NC_000005.9":"5","NC_000006.11":"6","NC_000007.13":"7","NC_000008.10":"8",
    "NC_000009.11":"9","NC_000010.10":"10","NC_000011.9":"11","NC_000012.11":"12",
    "NC_000013.10":"13","NC_000014.8":"14","NC_000015.9":"15","NC_000016.9":"16",
    "NC_000017.10":"17","NC_000018.9":"18","NC_000019.9":"19","NC_000020.10":"20",
    "NC_000021.8":"21","NC_000022.10":"22","NC_000023.10":"X","NC_000024.9":"Y",
    "NC_012920.1":"MT",
}
_NC_TO_CHR_38 = {
    "NC_000001.11":"1","NC_000002.12":"2","NC_000003.12":"3","NC_000004.12":"4",
    "NC_000005.10":"5","NC_000006.12":"6","NC_000007.14":"7","NC_000008.11":"8",
    "NC_000009.12":"9","NC_000010.11":"10","NC_000011.10":"11","NC_000012.12":"12",
    "NC_000013.11":"13","NC_000014.9":"14","NC_000015.10":"15","NC_000016.10":"16",
    "NC_000017.11":"17","NC_000018.10":"18","NC_000019.10":"19","NC_000020.11":"20",
    "NC_000021.9":"21","NC_000022.11":"22","NC_000023.11":"X","NC_000024.10":"Y",
    "NC_012920.1":"MT",
}


def _detect_build(ref_seq: str, ref_colls) -> Optional[str]:
    """
    Return '37' or '38' from referenceCollections (list OR string) or NC_ accession.

    FIX vs old code: referenceCollections is a LIST, not a string.
    Old code did `'GRCh38' in ref_colls` which silently fails on a list.
    """
    # Check list first
    if isinstance(ref_colls, list):
        joined = " ".join(str(x) for x in ref_colls).upper()
        if "GRCH38" in joined or "HG38" in joined:
            return "38"
        if "GRCH37" in joined or "HG19" in joined:
            return "37"

    # Check string value
    if isinstance(ref_colls, str):
        up = ref_colls.upper()
        if "GRCH38" in up or "HG38" in up:
            return "38"
        if "GRCH37" in up or "HG19" in up:
            return "37"

    # Fall back to NC_ accession version number
    # GRCh37 NC_ accessions have version ≤10 for autosomes; GRCh38 ≥11
    if ref_seq:
        if ref_seq in _NC_TO_CHR_38:
            return "38"
        if ref_seq in _NC_TO_CHR_37:
            return "37"
        m = re.match(r"NC_\d+\.(\d+)", ref_seq)
        if m:
            return "38" if int(m.group(1)) >= 11 else "37"

    return None


def _hgvs_to_coord(hgvs: str, ref_seq: str, build: str) -> str:
    """
    Convert 'NC_000010.10:g.96708886A>G' → '10-96708886-A-G'
    Falls back to the raw HGVS string if parsing fails.
    """
    if not hgvs:
        return ""

    acc, _, change = hgvs.partition(":")
    acc = acc.strip()
    change = change.strip()

    nc_map = _NC_TO_CHR_38 if build == "38" else _NC_TO_CHR_37
    chrom = (nc_map.get(acc)
             or nc_map.get(ref_seq, "")
             or acc)

    m = re.match(r"g\.([0-9]+)([A-Z]*)>?([A-Z]*)", change)
    if not m:
        return f"{chrom}-{change}" if chrom else hgvs

    pos, ref, alt = m.group(1), m.group(2), m.group(3)
    if ref and alt:
        return f"{chrom}-{pos}-{ref}-{alt}"
    return f"{chrom}-{pos}"


def _parse_variants(variants: list) -> tuple:
    """
    Parse PharmVar variant objects → (grch37_core, grch37_tag, grch38_core, grch38_tag).

    Fields confirmed from Postman probe:
      hgvs, referenceCollections (LIST), referenceSequence, position

    Returns two lists of coordinate strings (GRCh37 and GRCh38).  Callers
    decide core vs tag based on whether the *containing allele* is a core
    or sub-allele.
    """
    coords_37: list = []
    coords_38: list = []

    for var in variants:
        if not isinstance(var, dict):
            continue

        hgvs      = str(var.get("hgvs") or var.get("position") or "").strip()
        ref_seq   = str(var.get("referenceSequence") or "").strip()
        ref_colls = var.get("referenceCollections", [])   # always a list in PharmVar

        # Skip non-chromosomal reference sequences.
        # PharmVar uses RefSeqGene (NG_), RefSeqTranscript (NM_), and legacy (M_)
        # for gene-relative coordinates — these are NOT genomic positions.
        # We only want variants anchored to a chromosome (NC_ accession) or
        # explicitly tagged GRCh37/GRCh38 in referenceCollections.
        is_genomic_build = False
        if isinstance(ref_colls, list):
            colls_upper = " ".join(str(x) for x in ref_colls).upper()
            is_genomic_build = "GRCH3" in colls_upper  # covers GRCh37 and GRCh38
        if not is_genomic_build:
            # Accept only NC_ chromosomal accessions as fallback
            if not ref_seq.startswith("NC_"):
                continue  # NG_, NM_, M_, etc. — not chromosomal, skip

        build = _detect_build(ref_seq, ref_colls)
        if not build:
            continue

        coord = _hgvs_to_coord(hgvs, ref_seq, build)
        if not coord:
            continue

        if build == "37":
            coords_37.append(coord)
        else:
            coords_38.append(coord)

    return coords_37, coords_38


def _strip_gene_prefix(name: str, gene_symbol: str) -> str:
    """
    Strip a leading gene-symbol prefix from an allele/star-allele name,
    case-insensitively (the match is decided on uppercased strings, but the
    original casing of the remainder is preserved).

    FIX vs old code: a plain `s.startswith(gene_symbol)` silently fails to
    strip the prefix if the two APIs disagree on symbol casing, leaving the
    gene name stuck onto the star-allele key and breaking the PharmVar/CPIC
    join for that gene.
    """
    s = name.strip()
    if gene_symbol and s.upper().startswith(gene_symbol.upper()):
        s = s[len(gene_symbol):]
    return s.strip()


def _star_allele_name(allele_name: str, gene_symbol: str) -> str:
    """
    Extract the star-allele suffix from an allele name.

    PharmVar returns alleleName as either 'CYP2D6*1' or just '*1'.
    Both cases must yield '*1'.
    """
    s = _strip_gene_prefix(allele_name, gene_symbol)
    # Ensure it starts with * or a digit (covers rare non-star alleles)
    return s if s else allele_name.strip()


# Literal (non-star-allele) reference-name conventions CPIC uses for genes
# that aren't scored by activity/star nomenclature (e.g. CACNA1S, RYR1).
_REF_LITERAL_NAMES = {"reference", "normal", "normal function", "wild type", "wildtype"}
_REF_STAR_RE = re.compile(r"^\*1(\.\d+)?[A-Za-z]?$")


def _is_ref_star(name: str, gene: str) -> bool:
    """
    Loose match for a CPIC/PharmVar 'reference' allele name.

    Matches two families:
      1. Star nomenclature: *1, *1.001, *1A, 'CYP2D6*1', etc. (loose regex,
         gene prefix stripped first).
      2. Literal nomenclature used by genes CPIC doesn't score by star
         allele/activity value (CACNA1S, RYR1, ...): "Reference", "Normal",
         "Wild Type". Previously these genes' RefAllele was always N/A
         because only the star-regex branch existed.
    """
    s = _strip_gene_prefix(str(name), gene)
    if s.lower() in _REF_LITERAL_NAMES:
        return True
    return bool(_REF_STAR_RE.match(s))


def _pick_reference_allele(alleles: list) -> str:
    """
    Single shared implementation of reference-allele selection, used both
    for the per-gene RefAllele column and (previously duplicated) inline in
    build_gene_table. Priority:
      1. Star-family or literal reference-name match (_is_ref_star)
      2. CPIC 'isreference' flag
      3. activityscore == '1.0'
    """
    candidates = sorted(alleles, key=lambda r: str(r.get("name", "")))
    for r in candidates:
        gene = str(r.get("genesymbol") or "").strip()
        if _is_ref_star(str(r.get("name", "")), gene):
            return r.get("name", "")
    for r in candidates:
        if r.get("isreference") or r.get("isReference"):
            return r.get("name", "")
    for r in candidates:
        if str(r.get("activityscore", "")).strip() == "1.0":
            return r.get("name", "")
    return ""


# ══════════════════════════════════════════════════════════════════════════════
# PHASE 1 — FETCH DATA
# ══════════════════════════════════════════════════════════════════════════════

def fetch_pharmvar_alleles() -> list:
    """
    GET /genes/list → list of symbol strings
    GET /genes/{symbol} → dict with alleles[] embedded

    Returns a flat list of allele row dicts, one per (gene, alleleName).

    FIX: referenceCollections is a list — _detect_build handles both list/str.
    FIX: alleleName may or may not include gene prefix — _star_allele_name handles both,
         case-insensitively.
    """
    log.info("  [PharmVar] Fetching gene list …")
    raw_list = _http_get(f"{PHARMVAR_BASE}/genes/list", timeout=60)

    # /genes/list returns a plain list of strings or list of dicts
    symbols = []
    for item in (raw_list if isinstance(raw_list, list) else []):
        if isinstance(item, str):
            sym = item.strip()
        elif isinstance(item, dict):
            sym = (item.get("geneSymbol") or item.get("symbol") or "").strip()
        else:
            sym = ""
        if sym:
            symbols.append(sym)

    if not symbols:
        raise RuntimeError(
            f"PharmVar /genes/list returned no symbols. Raw={str(raw_list)[:300]}"
        )
    log.info("  [PharmVar] %d genes: %s", len(symbols), symbols)

    # Optionally dump raw response for one gene (debugging)
    debug_gene = os.environ.get("PROPEX_DEBUG_GENE", "")

    rows:   list = []
    failed: list = []

    for sym in symbols:
        try:
            data = _http_get(f"{PHARMVAR_BASE}/genes/{sym}", timeout=60)
        except Exception as exc:
            log.warning("  [PharmVar] %s fetch failed: %s", sym, exc)
            failed.append(sym)
            continue

        if not isinstance(data, dict):
            log.warning("  [PharmVar] Unexpected response type for %s: %s",
                        sym, type(data).__name__)
            failed.append(sym)
            continue

        if debug_gene and sym.upper() == debug_gene.upper():
            dump_path = os.path.join(OUTPUT_DIR, f"debug_{sym}_raw.json")
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            with open(dump_path, "w") as f:
                json.dump(data, f, indent=2)
            log.info("  [DEBUG] Raw PharmVar response for %s → %s", sym, dump_path)

        alleles = data.get("alleles") or data.get("haplotypes") or []
        if not alleles:
            log.warning("  [PharmVar] No alleles in response for %s", sym)

        for hap in alleles:
            if not isinstance(hap, dict):
                continue

            allele_name = str(hap.get("alleleName") or hap.get("name") or "").strip()
            if not allele_name:
                continue

            star = _star_allele_name(allele_name, sym)
            if not star:
                continue

            # Confirmed from Postman: alleleType is "Core" or "Sub" (never blank).
            # coreAllele is null for Core alleles, and set to the parent name for Subs.
            # e.g. *5 (Core):   alleleType="Core", coreAllele=null
            #      *5.001 (Sub): alleleType="Sub",  coreAllele="CYP2D6*5"
            # Use alleleType as the primary signal; coreAllele presence as fallback.
            allele_type_raw = str(hap.get("alleleType") or "").strip().lower()
            core_allele_ref = hap.get("coreAllele")  # null for Core, string for Sub
            is_sub_allele = (allele_type_raw == "sub") or bool(core_allele_ref)

            # Activity score and function come from the allele object directly
            activity_score = hap.get("activityScore")
            function_val   = hap.get("function") or hap.get("functionalStatus") or ""

            # SV flag: alleleType is always "Sub"/"Core" — useless for SV detection.
            # The real signal is in the description field:
            # e.g. "CYP2D6 full gene deletion", "gene duplication", "hybrid allele"
            #
            # FIX: a bare "structural" keyword previously matched negated
            # phrases too, e.g. "no structural variation identified" or "not
            # associated with structural variation", producing false SV=True.
            # Dropped the bare keyword; kept the specific terms plus the
            # explicit "structural variation" phrase check below (which is
            # itself still a positive-phrase match, not a negation-aware
            # parser — good enough given PharmVar's terse description style,
            # but worth revisiting if a genuine negated example turns up).
            desc = str(hap.get("description") or "").lower()
            func = str(hap.get("function") or "").lower()
            is_sv = any(k in desc or k in func for k in
                    ("deletion", "duplication", "hybrid",
                    "cnv", "copy number", "gene conversion"))
            if not is_sv and "structural variation" in desc:
                is_sv = True

            # Parse variant coordinates
            variants    = hap.get("variants") or []
            coords_37, coords_38 = _parse_variants(variants)

            # Core alleles → all variants go to Core bucket
            # Sub-alleles → variants that define this sub-allele go to Tag bucket
            #   (they are additional vs the core, so they are tag variants)
            if is_sub_allele:
                g37c, g37t = [], coords_37
                g38c, g38t = [], coords_38
            else:
                g37c, g37t = coords_37, []
                g38c, g38t = coords_38, []

            rows.append({
                "Gene":          sym,
                "StarAllele":    star,
                "ActivityScore": _fmt_score(activity_score),
                "Function":      _fmt_str(function_val),
                "GRCh37Core":    _fmt_coords(g37c),
                "GRCh37Tag":     _fmt_coords(g37t),
                "GRCh38Core":    _fmt_coords(g38c),
                "GRCh38Tag":     _fmt_coords(g38t),
                "SV":            _fmt_bool(is_sv),
            })

    if failed:
        log.warning("  [PharmVar] %d gene(s) failed: %s", len(failed), failed)
    log.info("  [PharmVar] %d allele rows from %d genes (%d failed)",
             len(rows), len(symbols), len(failed))
    return rows


def fetch_cpic_data() -> dict:
    """
    Fetch all required CPIC tables via PostgREST pagination.
    Returns a dict with keys: genes, alleles, pairs, diplotypes, gene_results
    """
    log.info("  [CPIC] Fetching genes …")
    genes = _cpic_paginate("gene")

    log.info("  [CPIC] Fetching alleles …")
    alleles = _cpic_paginate("allele")

    log.info("  [CPIC] Fetching pair_view (for Target/Control flags) …")
    pairs = _cpic_paginate("pair_view")

    log.info("  [CPIC] Fetching diplotypes …")
    diplotypes = _cpic_paginate("diplotype")

    log.info("  [CPIC] Fetching gene_result …")
    gene_results = _cpic_paginate("gene_result")

    log.info("  [CPIC] %d genes | %d alleles | %d pairs | %d diplotypes | %d gene_results",
             len(genes), len(alleles), len(pairs), len(diplotypes), len(gene_results))

    return {
        "genes":        genes,
        "alleles":      alleles,
        "pairs":        pairs,
        "diplotypes":   diplotypes,
        "gene_results": gene_results,
    }


def _extract_seq_pos(row: dict) -> Optional[int]:
    """
    Pull a numeric GRCh38 position out of a CPIC /sequence_location row,
    tolerating the schema variants the endpoint has used over time.

    Priority: explicit scalar columns first, then the JSONB `sequence_location`
    payload (GRCh38 block preferred, first available block as fallback).
    """
    # 1) Explicit scalar columns
    for col in ("position", "chromosomal_start_coordinate", "start",
                "grch38_start", "grch38position"):
        v = row.get(col)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue

    # 2) JSONB payload: {"GRCh38": {"start": 123, ...}, "GRCh37": {...}}
    payload = row.get("sequence_location")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            payload = None
    if isinstance(payload, dict):
        for asm_key in ("GRCh38", "grch38", "38"):
            block = payload.get(asm_key)
            if isinstance(block, dict):
                for pk in ("start", "position", "chromosomal_start_coordinate"):
                    try:
                        return int(block.get(pk))
                    except (TypeError, ValueError):
                        continue
        # last resort: any nested dict with a start/position
        for block in payload.values():
            if isinstance(block, dict):
                for pk in ("start", "position"):
                    try:
                        return int(block.get(pk))
                    except (TypeError, ValueError):
                        continue

    return None


def fetch_cpic_sequence_locations(genes: list) -> dict:
    """
    Tier-0 coordinate fallback: query CPIC's own /sequence_location table
    (GRCh38 positions only) for the given gene symbols.

    This replaces the broken call to fetch_cpic_data(seq_loc_genes) — that
    function fetches the five core CPIC tables and takes no arguments, so the
    old call raised `TypeError: fetch_cpic_data() takes 0 positional arguments
    but 1 was given` and aborted Phase 2.

    PostgREST filter: genesymbol=in.(GENE1,GENE2,...) — one paginated call per
    gene batch instead of one call per gene.

    Returns {(genesymbol, name): position_int} — keys present only for rows
    where a usable numeric position could be extracted.
    """
    genes = sorted({str(g).strip() for g in genes if str(g).strip()})
    if not genes:
        return {}

    result: dict = {}
    BATCH = 20  # keep the in.(...) URL comfortably short
    for i in range(0, len(genes), BATCH):
        batch = genes[i:i + BATCH]
        in_clause = ",".join(batch)
        try:
            rows = _cpic_paginate(
                "sequence_location",
                extra_params={"genesymbol": f"in.({in_clause})"},
            )
        except Exception as exc:
            log.warning("  [CPIC] sequence_location fetch failed for %s: %s",
                        batch, exc)
            continue

        for r in rows:
            if not isinstance(r, dict):
                continue
            gene = str(r.get("genesymbol") or "").strip()
            name = str(r.get("name") or "").strip()
            if not gene or not name:
                continue
            pos = _extract_seq_pos(r)
            if pos is not None and (gene, name) not in result:
                result[(gene, name)] = pos

    log.info("  [CPIC] sequence_location: %d positions for %d genes",
             len(result), len(genes))
    return result


def run_phase1() -> dict:
    log.info("═══ Phase 1: Parallel Fetch ═══")
    results: dict = {}
    errors:  dict = {}

    def _pv():
        try:
            rows = fetch_pharmvar_alleles()
            if not rows:
                raise RuntimeError("PharmVar returned zero allele rows (empty/truncated)")
            results["pharmvar"] = rows
        except Exception as exc:
            errors["pharmvar"] = str(exc)
            log.error("  PharmVar fetch failed: %s", exc)

    def _cp():
        try:
            data = fetch_cpic_data()
            # Treat it as failure if all sub-tables are empty
            if not any([data.get("genes"), data.get("alleles"),
                        data.get("diplotypes"), data.get("gene_results")]):
                raise RuntimeError("CPIC returned empty data on all endpoints")
            results["cpic"] = data
        except Exception as exc:
            errors["cpic"] = str(exc)
            log.error("  CPIC fetch failed: %s", exc)

    t1 = threading.Thread(target=_pv)
    t2 = threading.Thread(target=_cp)
    t1.start(); t2.start()
    t1.join();  t2.join()

    if "pharmvar" not in results and "cpic" not in results:
        return {"proceed": False, "reason": "all_sources_failed"}

    return {
        "proceed":  True,
        "partial":  bool(errors),
        "pharmvar": results.get("pharmvar", []),
        "cpic":     results.get("cpic", {}),
        "errors":   errors,
    }


# ══════════════════════════════════════════════════════════════════════════════
# FORMATTING HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _fmt_str(v) -> str:
    """Return string value or NA."""
    s = str(v).strip() if v is not None else ""
    return s if s else NA


def _fmt_score(v) -> str:
    """Activity score: preserve None distinction from 0."""
    if v is None:
        return NA
    s = str(v).strip()
    return s if s else NA


def _fmt_coords(coords: list) -> str:
    """Sorted for run-to-run stability: PharmVar's variants[] order isn't guaranteed."""
    clean = sorted(c for c in coords if c)
    return ", ".join(clean) if clean else NA


def _fmt_bool(v) -> str:        
    """Normalize Python bool to uppercase string for CSV/XLSX output."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    return _fmt_str(v)


# ══════════════════════════════════════════════════════════════════════════════
# PHASE 2 — BUILD THE 4 TABLES
# ══════════════════════════════════════════════════════════════════════════════

def _build_cpic_allele_index(cpic_alleles: list) -> dict:
    """
    Build {(genesymbol, name): {function, activityscore}} from CPIC /allele.

    CPIC allele fields (confirmed): genesymbol, name,
      clinicalfunctionalstatus, functionalstatus, activityscore, isreference.

    Priority for function: clinicalfunctionalstatus > functionalstatus > function
    """
    idx = {}
    for r in cpic_alleles:
        gene = str(r.get("genesymbol") or "").strip()
        name = str(r.get("name") or "").strip()
        if not gene or not name:
            continue

        func = (r.get("clinicalfunctionalstatus")
                or r.get("functionalstatus")
                or r.get("function")
                or "")
        score = r.get("activityscore")

        idx[(gene, name)] = {
            "function":     str(func).strip() if func else "",
            "activityscore": str(score).strip() if score is not None else "",
            "isreference":  bool(r.get("isreference") or r.get("isReference")),
        }
    return idx


def build_allele_table(pharmvar_rows: list, cpic_alleles: list, gene_chr_map: dict) -> list:
    """
    Merge PharmVar (coordinates, SV, star-allele roster) with CPIC
    (Function, ActivityScore — CPIC is the authoritative clinical source).

    Result: one row per unique (Gene, StarAllele), deduplicated.

    Coordinate/SV/roster data comes primarily from PharmVar + CPIC. CPIC-only
    alleles that still have no coordinate get a three-tier fallback:
      0. CPIC's own /sequence_location table (GRCh38 only) — direct name
         match inside CPIC's own schema, no cross-database join needed.
      1. rsID match via ClinVar (_clinvar_rsid_coords) — for alleles
         literally named by rsID, e.g. ABCG2's "rs2231142 reference (G)".
      2. Name-search match via ClinVar (_clinvar_name_coords) — everything
         still missing a coordinate after tiers 0-1. Free-text search, so
         it can in principle match the wrong record.

    No tier ever overwrites a coordinate an earlier tier (or PharmVar/CPIC
    directly) already supplied — only cells still N/A get filled. Anything
    still N/A after all three tiers stays N/A unless a legacy table fills
    it in Phase 2's patch step.
    """
    cpic_idx = _build_cpic_allele_index(cpic_alleles)

    # Index PharmVar rows — keep first occurrence of each (Gene, StarAllele)
    merged: dict = {}
    for r in pharmvar_rows:
        key = (r["Gene"], r["StarAllele"])
        if key not in merged:
            merged[key] = dict(r)

    # Override Function and ActivityScore with CPIC values where available
    for key, row in merged.items():
        cpic = cpic_idx.get(key)
        if not cpic:
            continue
        if cpic["function"]:
            row["Function"] = cpic["function"]
        if cpic["activityscore"]:
            row["ActivityScore"] = cpic["activityscore"]

    # Add CPIC-only alleles (not in PharmVar roster)
    cpic_only_keys: list = []
    for (gene, name), cpic in cpic_idx.items():
        key = (gene, name)
        if key not in merged:
            cpic_only_keys.append(key)
            merged[key] = {
                "Gene":          gene,
                "StarAllele":    name,
                "ActivityScore": cpic["activityscore"] or NA,
                "Function":      cpic["function"] or NA,
                "GRCh37Core":    NA,
                "GRCh37Tag":     NA,
                "GRCh38Core":    NA,
                "GRCh38Tag":     NA,
                "SV":            _fmt_bool(False),
            }

    # ── Tier 0: CPIC-native sequence_location (GRCh38 only) ──────────────────
    seq_loc_genes = sorted({g for g, _ in cpic_only_keys})
    seq_locs = fetch_cpic_sequence_locations(seq_loc_genes) if seq_loc_genes else {}

    seq_loc_resolved_keys: set = set()
    for key in cpic_only_keys:
        gene, _ = key
        pos = seq_locs.get(key)
        chrom = (gene_chr_map or {}).get(gene)
        if pos is None or not chrom:
            continue
        if merged[key]["GRCh38Core"] == NA:
            merged[key]["GRCh38Core"] = f"{chrom}-{pos}"
            seq_loc_resolved_keys.add(key)

    # ── Tier 1: rsID → ClinVar coordinate fallback ────────────────────────────
    rsid_map: dict = {}
    for key in cpic_only_keys:
        _, name = key
        rsid = _extract_rsid(name)
        if rsid:
            rsid_map[key] = rsid

    rsid_resolved_keys: set = set()
    if rsid_map:
        log.info("  [Phase2] resolving ClinVar coordinates for %d rsID-named "
                 "CPIC-only alleles …", len(rsid_map))
        coords = _clinvar_rsid_coords(sorted(set(rsid_map.values())))
        for key, rsid in rsid_map.items():
            hit = coords.get(rsid)
            if not hit:
                continue
            if hit.get("37") and merged[key]["GRCh37Core"] == NA:
                merged[key]["GRCh37Core"] = hit["37"]
            if hit.get("38") and merged[key]["GRCh38Core"] == NA:
                merged[key]["GRCh38Core"] = hit["38"]
            rsid_resolved_keys.add(key)

    # ── Tier 2: free-text name → ClinVar coordinate fallback ──────────────────
    name_match_candidates = [
        key for key in cpic_only_keys
        if key not in rsid_resolved_keys
        and merged[key]["GRCh37Core"] == NA
    ]
    if name_match_candidates:
        log.info("  [Phase2] attempting low-confidence ClinVar name-match for "
                 "%d remaining CPIC-only alleles …", len(name_match_candidates))
        name_hits = _clinvar_name_coords(list(name_match_candidates))
        for key in name_match_candidates:
            hit = name_hits.get(key)
            if not hit:
                continue
            if key in seq_loc_resolved_keys:
                # Only trust the name-match if it lands on CPIC's GRCh38 position
                if hit.get("38") != merged[key]["GRCh38Core"]:
                    continue
            if hit.get("37") and merged[key]["GRCh37Core"] == NA:
                merged[key]["GRCh37Core"] = hit["37"]
            if hit.get("38") and merged[key]["GRCh38Core"] == NA:
                merged[key]["GRCh38Core"] = hit["38"]

    rows = sorted(merged.values(), key=lambda r: (r["Gene"], r["StarAllele"]))
    for row in rows:
        for col in ("Function", "ActivityScore",
                    "GRCh37Core", "GRCh37Tag", "GRCh38Core", "GRCh38Tag"):
            if not row.get(col):
                row[col] = NA

    log.info("  [Phase2] allele_table: %d rows", len(rows))
    return rows

def build_gene_table(cpic_genes: list, clinvar_sv_genes: set, clinvar_regions: dict,
                     cpic_alleles: list, cpic_pairs: list, clinvar_strand_map: dict) -> list:
    """
    Build gene-level metadata from CPIC /gene + /pair_view + ClinVar.

    Column derivation:
      Target    — gene appears in at least one CPIC pair (has a guideline);
                  FALSE for paralogs/pseudogenes like CYP2A7
      Control   — gene has no alleles AND no guideline pair (pure control gene)
      Paralog   — CPIC gene field 'chromosomicgene' (the gene this one is a
                  paralog of); also 'paralogof' if present
      Variants  — CPIC /allele returns >1 non-reference allele for this gene
      SV        — CPIC gene field 'hasstructuralvariation'; ClinVar structural
                  variant records (copy number gain/loss, deletion, duplication)
                  as fallback (replaces the old PharmVar alleleType heuristic)
      GRCh37Region/GRCh38Region — ClinVar variant-coordinate span (see
                  fetch_clinvar_gene_regions) is the ONLY source for these —
                  CPIC's /gene has no coordinate fields at all, and PharmVar
                  only carries variant-level positions, not a gene's overall
                  span. Left N/A when ClinVar has nothing, unless a legacy
                  table fills it in Phase 2's patch step.
      Strand    — ClinVar's own per-variant 'genes' field (see
                  fetch_clinvar_gene_strand), consistent across records;
                  left N/A if ClinVar disagrees with itself or has no record.
                  The legacy table can fill it if still N/A.
      GRCh37/38ExonStarts/Ends — CPIC gene fields grch37exonstarts etc.
        (comma-separated lists stored in the DB) when present; left N/A when
        unavailable. Exon-level boundaries are NOT reliably available from
        PharmVar or ClinVar either, so a legacy table is the only fallback
        for this column.
    """
    # ── Genes with a CPIC guideline pair → Target = TRUE ─────────────────────
    # pair_view has a 'genesymbol' column listing every gene in the pair
    genes_with_pair: set = set()
    for p in cpic_pairs:
        # pair_view may list genes as 'genesymbol' (string) or 'genes' (list)
        sym = p.get("genesymbol") or ""
        if isinstance(sym, str) and sym.strip():
            genes_with_pair.add(sym.strip())
        genes_list = p.get("genes") or []
        if isinstance(genes_list, list):
            for g in genes_list:
                if isinstance(g, str) and g.strip():
                    genes_with_pair.add(g.strip())

    # ── Allele counts per gene → Variants flag ────────────────────────────────
    # A gene has Variants=TRUE if CPIC defines at least one non-reference allele
    allele_count: dict = {}
    for r in cpic_alleles:
        g = str(r.get("genesymbol") or "").strip()
        if not g:
            continue
        # isreference=True means it is the reference — we want non-reference count
        is_ref = bool(r.get("isreference") or r.get("isReference"))
        if not is_ref:
            allele_count[g] = allele_count.get(g, 0) + 1

    # ── SV genes from ClinVar (fallback when CPIC's own flag is unset) ────────
    genes_with_sv_clinvar: set = set(clinvar_sv_genes or ())

    # ── Reference allele per gene (shared helper — see _pick_reference_allele) ─
    by_gene: dict = {}
    for r in cpic_alleles:
        g = str(r.get("genesymbol") or "").strip()
        if g:
            by_gene.setdefault(g, []).append(r)

    ref_map: dict = {gene: _pick_reference_allele(alleles) for gene, alleles in by_gene.items()}

    # ── Build rows ────────────────────────────────────────────────────────────
    rows = []
    for g in cpic_genes:
        sym = str(g.get("symbol") or "").strip()
        if not sym:
            continue

        # Chromosomal region — CPIC /gene only returns 'chr' (e.g. "chr22").
        # Full coordinates (start, end) come from the ClinVar fallback below;
        # strand has no source in PharmVar/CPIC/ClinVar, so it stays N/A here.
        g37_region = NA
        g38_region = NA
        strand = NA

        # PhenotypeMethod
        pm_raw = (g.get("phenotypemethods") or g.get("phenotypeMethods")
                  or g.get("lookupmethod")  or g.get("lookupMethod") or "")
        if isinstance(pm_raw, list):
            phenotype_method = ", ".join(str(x) for x in pm_raw if x)
        else:
            phenotype_method = str(pm_raw).strip()
        phenotype_method = phenotype_method or NA

        # Reference / default allele
        ref_allele   = ref_map.get(sym, "") or NA
        grch37_default = ref_allele
        grch38_default = ref_allele

        # ── Target: has at least one CPIC guideline pair ──────────────────────
        target = sym in genes_with_pair

        # ── Control: in gene table, no guideline pair, no alleles, no paralog ──
        # Paralogs (like CYP2A7) are NOT control genes — they are pseudogenes.
        # A true control gene has no alleles, no guideline, and no paralog.
        has_alleles = allele_count.get(sym, 0) > 0
        has_paralog = bool(g.get("chromosomicgene") or g.get("paralogof") or g.get("paralog"))
        control = (not target) and (not has_alleles) and (not has_paralog)

        # ── Paralog: CPIC stores this as 'chromosomicgene' for pseudogenes,
        #   or 'paralogof' / 'paralog' depending on schema version ────────────
        paralog = (g.get("chromosomicgene")
                   or g.get("paralogof")
                   or g.get("paralog")
                   or "") or NA
        if isinstance(paralog, list):
            paralog = ", ".join(str(x) for x in paralog if x) or NA

        # ── Variants: has non-reference alleles in CPIC ───────────────────────
        variants = has_alleles

        # ── SV: CPIC gene field first, ClinVar structural-variant records ─────
        # as fallback. CPIC field names seen in the wild: hasstructuralvariation,
        # has_structural_variation, structuralvariation
        sv_cpic = (g.get("hasstructuralvariation")
                   or g.get("has_structural_variation")
                   or g.get("structuralvariation")
                   or False)
        # Normalise — CPIC may return True/False or "t"/"f" (PostgreSQL bool)
        if isinstance(sv_cpic, str):
            sv_cpic = sv_cpic.lower() in ("t", "true", "yes", "1")
        sv = bool(sv_cpic) or (sym in genes_with_sv_clinvar)

        # ── Exon coordinates — CPIC gene fields only; no other DB fallback ────
        def _exon(val) -> str:
            if val is None:
                return NA
            if isinstance(val, list):
                joined = ",".join(str(x) for x in val if x is not None)
                return joined if joined else NA
            s = str(val).strip().rstrip(",")
            return s if s else NA

        grch37_exon_starts = _exon(g.get("grch37exonstarts") or g.get("grch37ExonStarts"))
        grch37_exon_ends   = _exon(g.get("grch37exonends")   or g.get("grch37ExonEnds"))
        grch38_exon_starts = _exon(g.get("grch38exonstarts") or g.get("grch38ExonStarts"))
        grch38_exon_ends   = _exon(g.get("grch38exonends")   or g.get("grch38ExonEnds"))

        rows.append({
            "Gene":              sym,
            "Target":            _fmt_bool(target),
            "Control":           _fmt_bool(control),
            "Paralog":           paralog,
            "Variants":          _fmt_bool(variants),
            "SV":                _fmt_bool(sv),
            "PhenotypeMethod":   phenotype_method,
            "RefAllele":         ref_allele,
            "GRCh37Default":     grch37_default,
            "GRCh38Default":     grch38_default,
            "Strand":            strand,
            "GRCh37Region":      g37_region,
            "GRCh38Region":      g38_region,
            "GRCh37ExonStarts":  grch37_exon_starts,
            "GRCh37ExonEnds":    grch37_exon_ends,
            "GRCh38ExonStarts":  grch38_exon_starts,
            "GRCh38ExonEnds":    grch38_exon_ends,
        })

    # ClinVar region fallback — the only source in this pipeline that supplies
    # GRCh37Region/GRCh38Region at all (CPIC has no coordinate fields; PharmVar
    # only carries variant-level positions, not a gene's overall span).
    for row in rows:
        patch = (clinvar_regions or {}).get(row["Gene"])
        if patch:
            if row["GRCh37Region"] == NA and patch.get("37"):
                row["GRCh37Region"] = patch["37"]
            if row["GRCh38Region"] == NA and patch.get("38"):
                row["GRCh38Region"] = patch["38"]

        if row["Strand"] == NA:
            strand = (clinvar_strand_map or {}).get(row["Gene"])
            if strand:
                row["Strand"] = strand

    log.info("  [Phase2] gene_table: %d rows", len(rows))
    return rows


def build_diplotype_table(cpic_diplotypes: list) -> list:
    """
    Build from CPIC /diplotype view.

    Confirmed fields: genesymbol, diplotype, generesult (the phenotype result).
    The 'result' column also appears in some API versions.
    """
    rows: list = []
    seen: set  = set()

    for d in cpic_diplotypes:
        gene  = str(d.get("genesymbol") or "").strip()
        diplo = str(d.get("diplotype")  or "").strip()
        # Try both confirmed column names for phenotype
        pheno = (d.get("generesult")
                 or d.get("result")
                 or d.get("phenotype")
                 or "")
        pheno = str(pheno).strip()

        if not gene or not diplo:
            continue
        key = (gene, diplo)
        if key in seen:
            continue
        seen.add(key)

        rows.append({
            "Gene":      gene,
            "Diplotype": diplo,
            "Phenotype": pheno or NA,
        })

    log.info("  [Phase2] diplotype_table: %d rows", len(rows))
    return rows


def build_phenotype_table(cpic_gene_results: list) -> list:
    rows, seen = [], set()
    for r in cpic_gene_results:
        gene  = r.get("genesymbol", "")
        pheno = r.get("result", "")
        prio  = r.get("ehrpriority") or r.get("ehrPriority") or ""
        if not gene or not pheno:
            continue
        key = (gene, pheno)
        if key in seen:
            continue
        seen.add(key)
        rows.append({"Gene": gene, "Phenotype": pheno, "Priority": prio})
    log.info("  [Phase2] phenotype-table: %d rows", len(rows))
    return rows

# ══════════════════════════════════════════════════════════════════════════════
# CLINVAR SV FALLBACK  (replaces PharmVar as the gene_table SV source)
# ══════════════════════════════════════════════════════════════════════════════

_CLINVAR_SV_TYPES = (
    '"copy number loss"[Type of variant]',
    '"copy number gain"[Type of variant]',
    'deletion[Type of variant]',
    'duplication[Type of variant]',
)


def fetch_clinvar_sv_genes(symbols: list) -> set:
    """
    Query ClinVar (via NCBI eUtils esearch, db=clinvar) for genes that have at
    least one submitted structural-variant record (copy number gain/loss,
    deletion, duplication).

    Replaces the old PharmVar-derived `genes_with_sv_pharmvar` set used in
    build_gene_table — PharmVar's alleleType field only distinguishes Core/Sub
    and can't be used for SV detection, so gene_table now sources SV status
    from ClinVar instead (CPIC's own hasstructuralvariation flag remains the
    primary signal; ClinVar is the fallback).

    Returns a set of gene symbols with at least one matching ClinVar record.
    A per-gene lookup is used (retmax=0, count-only) since OR-ing genes into
    one query would only return a combined count, not a per-gene breakdown.
    Calls are rate-limited/retried via _eutils_request.
    """
    sv_genes: set = set()
    type_clause = " OR ".join(_CLINVAR_SV_TYPES)

    for sym in symbols:
        term = f"{sym}[gene] AND ({type_clause})"
        try:
            data = _eutils_request(
                "GET", "esearch.fcgi",
                params={"db": "clinvar", "term": term,
                        "retmax": 0, "retmode": "json"},
            )
            count = int(data.get("esearchresult", {}).get("count", 0))
            if count > 0:
                sv_genes.add(sym)
        except Exception as exc:
            log.warning("  [ClinVar] SV lookup failed for %s: %s", sym, exc)

    log.info("  [ClinVar] %d/%d genes flagged with structural variants",
             len(sv_genes), len(symbols))
    return sv_genes


_CLINVAR_ASSEMBLIES = ("GRCh37", "GRCh38")


def fetch_clinvar_gene_regions(symbols: list, max_variants_per_gene: int = 2000) -> dict:
    """
    Approximate GRCh37/GRCh38 gene regions from ClinVar variant coordinates.

    ClinVar's variation esummary records carry a `variation_loc` list with an
    entry per assembly (GRCh37 *and* GRCh38 simultaneously). For each gene,
    this pulls up to `max_variants_per_gene` submitted variants and takes a
    trimmed min/max start-stop per assembly as the region span.

    This is the ONLY source in this pipeline for gene-level GRCh37/GRCh38
    regions — CPIC's /gene has no coordinate fields, and PharmVar only
    carries variant-level positions, not a gene's overall span. It is a
    best-effort approximation bounded by whichever variants ClinVar happens
    to have on record — it is not guaranteed to reach the true outer
    boundary of the gene the way a dedicated gene-model source would.

    FIX: ClinVar's `[gene]` search term is not a strict "lies inside this
    gene's boundaries" filter — it also matches overlapping, readthrough, or
    otherwise mis-tagged records. A single such outlier used to blow the
    naive min/max span out to tens of megabases (e.g. F5 previously came
    back as a ~105 Mb "gene region"). Outlier trimming now applies: the
    top/bottom 5% of coordinates are dropped before taking min/max, so one
    stray record can't set the bound. (The previous cross-check against an
    NCBI Gene reference span has been removed along with the NCBI Gene
    lookup itself — see module docstring — so this trim is now the only
    guard against a mistagged outlier; a wrong-but-plausible-looking span is
    no longer caught, only a wildly-outsized one.)

    Returns {symbol: {"37": "chr:start-end" or None, "38": "chr:start-end" or None}}
    """
    result: dict = {}

    for sym in symbols:
        try:
            sv_exclusion = "NOT (" + " OR ".join(_CLINVAR_SV_TYPES) + ")"
            data = _eutils_request(
                "GET", "esearch.fcgi",
                params={"db": "clinvar",
                        "term": f"{sym}[gene] {sv_exclusion}",
                        "retmax": max_variants_per_gene, "retmode": "json"},
            )
            ids = data.get("esearchresult", {}).get("idlist", [])
        except Exception as exc:
            log.warning("  [ClinVar] region esearch failed for %s: %s", sym, exc)
            continue

        if not ids:
            continue

        # chrom, list of (start, stop) tuples per assembly
        raw_coords = {asm: [] for asm in _CLINVAR_ASSEMBLIES}
        chrom_by_asm = {asm: None for asm in _CLINVAR_ASSEMBLIES}

        for i in range(0, len(ids), 100):
            try:
                data = _eutils_request(
                    "GET", "esummary.fcgi",
                    params={"db": "clinvar", "id": ",".join(ids[i:i + 100]),
                            "retmode": "json"},
                )
                docs = data.get("result", {})
            except Exception as exc:
                log.warning("  [ClinVar] region esummary failed for %s: %s", sym, exc)
                continue

            for uid, doc in docs.items():
                if uid == "uids" or not isinstance(doc, dict):
                    continue
                for vset in doc.get("variation_set") or []:
                    for loc in vset.get("variation_loc") or []:
                        asm = loc.get("assembly_name", "")
                        if asm not in raw_coords:
                            continue
                        try:
                            start = int(loc.get("start"))
                            stop  = int(loc.get("stop"))
                        except (TypeError, ValueError):
                            continue
                        raw_coords[asm].append((start, stop))
                        if chrom_by_asm[asm] is None:
                            chrom_by_asm[asm] = str(loc.get("chr") or "").strip()

        entry = {}
        for asm, key in (("GRCh37", "37"), ("GRCh38", "38")):
            coords = raw_coords[asm]
            chrom  = chrom_by_asm[asm]
            if not coords or not chrom:
                entry[key] = None
                continue

            # Trim outliers: drop the extreme 5% at each end before taking
            # min/max, so one mistagged variant can't set the whole span.
            starts = sorted(c[0] for c in coords)
            stops  = sorted(c[1] for c in coords)
            trim = len(coords) // 100  
            lo = starts[trim] if trim < len(starts) else starts[0]
            hi = stops[len(stops) - 1 - trim] if trim < len(stops) else stops[-1]
            if hi < lo:
                lo, hi = min(starts), max(stops)

            entry[key] = f"{chrom}:{lo}-{hi}"

        if entry.get("37") or entry.get("38"):
            result[sym] = entry

    log.info("  [ClinVar] region data resolved for %d/%d genes", len(result), len(symbols))
    return result

# ══════════════════════════════════════════════════════════════════════════════
# CLINVAR rsID COORDINATE FALLBACK (for CPIC-only, rsID-named alleles)
#
# NOTE: this replaces the old NCBI dbSNP fallback removed in the 2026-08
# data-source audit. It queries ClinVar itself (db=clinvar), not dbSNP
# (db=snp) — ClinVar is one of this pipeline's three approved sources.
# Coverage is narrower than dbSNP would give: ClinVar only knows about
# variants it has curated a record for, whereas dbSNP indexes essentially
# every known variant. An rsID-named CPIC allele that dbSNP would have
# resolved may still end up N/A here if ClinVar has no record for it. That
# narrower coverage is the accepted tradeoff for staying inside the
# PharmVar/CPIC/ClinVar-only source constraint.
# ══════════════════════════════════════════════════════════════════════════════

_RSID_RE = re.compile(r"\brs\d+\b", re.IGNORECASE)


def _extract_first_clinvar_coords(doc: dict) -> dict:
    """
    Extract the first GRCh37/GRCh38 coordinate pair from a ClinVar
    esummary document.  Returns {"37": "chrom-pos" or None,
    "38": "chrom-pos" or None}.
    """
    result = {"37": None, "38": None}
    if not isinstance(doc, dict):
        return result
    for vset in doc.get("variation_set") or []:
        for loc in vset.get("variation_loc") or []:
            asm = str(loc.get("assembly_name") or "")
            key = "37" if asm == "GRCh37" else "38" if asm == "GRCh38" else None
            if not key or result[key]:
                continue
            chrom = str(loc.get("chr") or "").strip()
            start = loc.get("start")
            if chrom and start is not None:
                result[key] = f"{chrom}-{start}"
    return result


def _extract_rsid(name: str) -> Optional[str]:
    """
    Pull an rsID out of a CPIC allele name, e.g.
    'rs2231142 reference (G)' -> 'rs2231142'. Returns None if no rsID
    pattern is present (multi-variant haplotype names, plain star alleles,
    literal names like 'Reference', HGVS-coding names like 'c.3257G>A',
    etc. — none of those are resolvable this way).
    """
    m = _RSID_RE.search(name)
    return m.group(0).lower() if m else None


def _clinvar_rsid_coords(rsids: list) -> dict:
    """
    Resolve a batch of rsIDs to GRCh37/GRCh38 coordinates via ClinVar.

    ClinVar cross-references dbSNP rsIDs on the variant records it curates,
    and its esummary `variation_loc` block carries per-assembly genomic
    coordinates — the same structure already used by
    fetch_clinvar_gene_regions() for gene-level spans, just resolved per
    variant instead of aggregated per gene.

    One rsID at a time (rather than a batched OR query) so a bad/unknown
    rsID can't silently swallow the others in the same call; each call is
    still rate-limited/retried via the shared _eutils_request helper.

    Returns {rsid: {"37": "chrom-pos" or None, "38": "chrom-pos" or None}}
    — an rsid key is present only if ClinVar resolved at least one assembly.
    """
    result: dict = {}
    if not rsids:
        return result

    for rsid in rsids:
        try:
            data = _eutils_request(
                "GET", "esearch.fcgi",
                params={"db": "clinvar", "term": f"{rsid}[rsid]",
                        "retmax": 5, "retmode": "json"},
            )
            ids = data.get("esearchresult", {}).get("idlist", [])
        except Exception as exc:
            log.warning("  [ClinVar] rsid esearch failed for %s: %s", rsid, exc)
            continue

        if not ids:
            continue

        try:
            data = _eutils_request(
                "GET", "esummary.fcgi",
                params={"db": "clinvar", "id": ",".join(ids[:5]), "retmode": "json"},
            )
            docs = data.get("result", {})
        except Exception as exc:
            log.warning("  [ClinVar] rsid esummary failed for %s: %s", rsid, exc)
            continue

        entry = {"37": None, "38": None}
        for uid, doc in docs.items():
            if uid == "uids":
                continue
            entry = _extract_first_clinvar_coords(doc)
            if entry["37"] or entry["38"]:
                break  # first record with usable coordinates is good enough

        if entry["37"] or entry["38"]:
            result[rsid] = entry

    log.info("  [ClinVar] resolved coordinates for %d/%d rsIDs", len(result), len(rsids))
    return result

def fetch_clinvar_gene_strand(symbols: list) -> dict:
    """
    Resolve gene strand from ClinVar's own esummary 'genes' field, using
    the SAME SV-exclusion clause as fetch_clinvar_gene_regions() to avoid
    picking up large CNV/syndromic records that overlap many genes.

    Only trusts a record if the target gene is the sole (or first-listed,
    <=3 total) gene on that record — filters out records that merely
    overlap the gene without being specifically about it.

    Checks up to 5 qualifying records per gene and requires them to agree;
    disagreement is logged and the gene is left unresolved (None) rather
    than guessed at.

    Returns {symbol: "+" or "-"} — only for genes with a confident, single
    consistent strand across checked records.
    """
    result: dict = {}
    sv_exclusion = "NOT (" + " OR ".join(_CLINVAR_SV_TYPES) + ")"

    for sym in symbols:
        try:
            data = _eutils_request(
                "GET", "esearch.fcgi",
                params={"db": "clinvar", "term": f"{sym}[gene] {sv_exclusion}",
                        "retmax": 20, "retmode": "json"},
            )
            ids = data.get("esearchresult", {}).get("idlist", [])
        except Exception as exc:
            log.warning("  [ClinVar] strand esearch failed for %s: %s", sym, exc)
            continue

        if not ids:
            continue

        try:
            data = _eutils_request(
                "GET", "esummary.fcgi",
                params={"db": "clinvar", "id": ",".join(ids), "retmode": "json"},
            )
            docs = data.get("result", {})
        except Exception as exc:
            log.warning("  [ClinVar] strand esummary failed for %s: %s", sym, exc)
            continue

        strands_seen: set = set()
        checked = 0
        for uid in ids:
            doc = docs.get(uid)
            if not isinstance(doc, dict):
                continue
            genes_field = doc.get("genes") or []
            if not genes_field or len(genes_field) > 3:
                continue
            if genes_field[0].get("symbol") != sym:
                continue
            strand = genes_field[0].get("strand")
            if strand in ("+", "-"):
                strands_seen.add(strand)
                checked += 1
            if checked >= 5:
                break

        if len(strands_seen) == 1:
            result[sym] = strands_seen.pop()
        elif len(strands_seen) > 1:
            log.warning("  [ClinVar] inconsistent strand for %s: %s — leaving N/A",
                        sym, strands_seen)

    log.info("  [ClinVar] strand resolved for %d/%d genes", len(result), len(symbols))
    return result

def _clinvar_name_coords(items: list) -> dict:
    """
    Best-effort ClinVar variant-NAME lookup for CPIC-only alleles that have
    no rsID in their name — HGVS coding notation (CACNA1S's "c.3257G>A"),
    legacy protein-change shorthand (CFTR's "A1067T", "D110E"), or legacy
    intronic "->" notation (CFTR's "2789+5G->A", "3849+10kbC->T").

    LOWER CONFIDENCE than _clinvar_rsid_coords, deliberately: an rsID is a
    unique identifier, so a match is unambiguous. A free-text name search
    can in principle match the wrong record — short protein-shorthand names
    like "A1067T" aren't guaranteed unique across ClinVar, and legacy "->"
    notation may not line up exactly with however ClinVar has titled the
    variant. There is no per-row confidence marker in allele_table's output
    columns, so this function does not decide for itself how "trustworthy"
    a hit is — it just returns what ClinVar's text search returned for the
    best-matching spelling tried; callers/consumers should treat any
    coordinate that didn't come from PharmVar or an rsID-named allele as
    worth spot-checking if precision matters.

    Tries the name as given, then (if different) a normalized form with
    CFTR-style "->" arrows converted to standard HGVS ">" — e.g.
    "2789+5G->A" -> "2789+5G>A" — since ClinVar stores HGVS with ">", not
    the legacy arrow. Both attempts are scoped to the gene via ClinVar's
    [gene] field so a short shorthand name can't match a different gene's
    variant of the same name.

    Returns {(gene, name): {"37": "chrom-pos" or None, "38": ... or None}}
    — a key is present only if at least one assembly resolved.
    """
    result: dict = {}
    if not items:
        return result

    for gene, name in items:
        variants_to_try = [name]
        normalized = name.replace("->", ">")
        if normalized != name:
            variants_to_try.append(normalized)

        ids: list = []
        matched_spelling = None
        for variant_name in variants_to_try:
            safe_name = variant_name.replace('"', '')
            term = f'{gene}[gene] AND "{safe_name}"'
            try:
                data = _eutils_request(
                    "GET", "esearch.fcgi",
                    params={"db": "clinvar", "term": term,
                            "retmax": 5, "retmode": "json"},
                )
                ids = data.get("esearchresult", {}).get("idlist", [])
            except Exception as exc:
                log.warning("  [ClinVar] name esearch failed for %s %r: %s",
                            gene, variant_name, exc)
                ids = []
            if ids:
                matched_spelling = variant_name
                break  # first spelling that returns a hit wins

        if not ids:
            continue

        try:
            data = _eutils_request(
                "GET", "esummary.fcgi",
                params={"db": "clinvar", "id": ",".join(ids[:5]), "retmode": "json"},
            )
            docs = data.get("result", {})
        except Exception as exc:
            log.warning("  [ClinVar] name esummary failed for %s %r: %s", gene, name, exc)
            continue

        entry = {"37": None, "38": None}
        for uid, doc in docs.items():
            if uid == "uids":
                continue
            entry = _extract_first_clinvar_coords(doc)
            if entry["37"] or entry["38"]:
                break

        if entry["37"] or entry["38"]:
            log.info("  [ClinVar] name-matched %s %r via spelling %r — "
                     "low-confidence, verify", gene, name, matched_spelling)
            result[(gene, name)] = entry

    log.info("  [ClinVar] name-match resolved %d/%d alleles (low-confidence — verify)",
             len(result), len(items))
    return result


# ══════════════════════════════════════════════════════════════════════════════
# LEGACY FALLBACK
#
# Last-resort, local-only patch source. Only fills cells that are still N/A
# after PharmVar + CPIC + ClinVar have all had a chance to populate them.
# ══════════════════════════════════════════════════════════════════════════════

LEGACY_DIR = os.environ.get("PROPEX_LEGACY_DIR", "legacy")


def _load_legacy_table(name: str, col_lookup: dict) -> dict:
    # Accept both underscore and hyphen spellings (gene_table.csv / gene-table.csv)
    candidates = [
        os.path.join(LEGACY_DIR, f"{name}.csv"),
        os.path.join(LEGACY_DIR, f"{name.replace('_', '-')}.csv"),
    ]
    path = next((p for p in candidates if os.path.exists(p)), None)
    if path is None:
        log.warning("  [Legacy] %s not found — tried %s (LEGACY_DIR=%s)",
                    name, " and ".join(os.path.abspath(p) for p in candidates), LEGACY_DIR)
        return {}

    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [_remap_external_row(r, col_lookup) for r in csv.DictReader(f)]

    if not rows:
        log.warning("  [Legacy] %s loaded from %s but contained 0 usable rows",
                    name, os.path.abspath(path))
        return {}

    log.info("  [Legacy] %s loaded from %s (%d rows)", name, os.path.abspath(path), len(rows))

    if name == "gene_table":
        return {r.get("Gene", ""): r for r in rows if r.get("Gene")}
    if name == "allele_table":
        return {(r.get("Gene", ""), r.get("StarAllele", "")): r
                for r in rows if r.get("Gene") and r.get("StarAllele")}
    return {}


def _patch_na(rows: list, source_index: dict, key_fields: tuple, source_label: str) -> int:
    """
    In-place: fill any cell still N/A in `rows` using `source_index`, keyed
    by `key_fields`. Never overwrites a value ProPEx's own sources already
    populated. Returns count of cells patched (for logging).

    Warns (rather than silently logging 0) when zero cells were patched
    despite the source having rows for genes that are actually present in
    `rows` — that combination means the source matched by key but not by
    column, which is the signature of a header-mapping drift between the
    legacy CSV and ProPEx's own column names.
    """
    patched = 0
    matched_keys = 0
    for row in rows:
        key = row.get(key_fields[0], "") if len(key_fields) == 1 \
            else tuple(row.get(f, "") for f in key_fields)
        source_row = source_index.get(key)
        if not source_row:
            continue
        matched_keys += 1
        for col in row:
            if col in key_fields or row[col] != NA:
                continue
            val = str(source_row.get(col, "")).strip()
            if val and val != NA:
                row[col] = val
                patched += 1

    if patched == 0 and matched_keys > 0:
        log.warning("  [Patch:%s] matched %d rows by key but patched 0 cells — "
                    "likely a column-name mapping mismatch, not a genuine lack "
                    "of data", source_label, matched_keys)
    else:
        log.info("  [Patch:%s] filled %d N/A cells", source_label, patched)
    return patched

def run_phase2(pharmvar_rows: list, cpic: dict) -> dict:
    log.info("═══ Phase 2: Build Tables ═══")

    seen_pv: set = set()
    pv_clean: list = []
    for r in pharmvar_rows:
        key = (r["Gene"], r["StarAllele"])
        if key not in seen_pv:
            seen_pv.add(key)
            pv_clean.append(r)

    dropped = len(pharmvar_rows) - len(pv_clean)
    if dropped:
        log.warning("  Dropped %d duplicate PharmVar rows", dropped)

    gene_symbols = [str(g.get("symbol") or "").strip()
                    for g in cpic.get("genes", [])]
    gene_symbols = [s for s in gene_symbols if s]

    gene_chr_map = {
        str(g.get("symbol") or "").strip(): str(g.get("chr") or "").lstrip("chr").strip()
        for g in cpic.get("genes", [])
        if g.get("symbol") and g.get("chr")
    }

    allele_table = build_allele_table(pv_clean, cpic.get("alleles", []), gene_chr_map)

    clinvar_sv_genes   = fetch_clinvar_sv_genes(gene_symbols)
    clinvar_regions    = fetch_clinvar_gene_regions(gene_symbols)
    clinvar_strand_map = fetch_clinvar_gene_strand(gene_symbols)

    gene_table = build_gene_table(cpic.get("genes", []), clinvar_sv_genes,
                                   clinvar_regions, cpic.get("alleles", []),
                                   cpic.get("pairs", []), clinvar_strand_map)
    diplotype_table = build_diplotype_table(cpic.get("diplotypes", []))
    phenotype_table = build_phenotype_table(cpic.get("gene_results", []))

    legacy_gene = _load_legacy_table("gene_table", _GENE_TABLE_COL_LOOKUP)
    if legacy_gene:
        _patch_na(gene_table, legacy_gene, ("Gene",), "legacy/gene_table.csv")

    legacy_allele = _load_legacy_table("allele_table", _ALLELE_TABLE_COL_LOOKUP)
    if legacy_allele:
        _patch_na(allele_table, legacy_allele,
                  ("Gene", "StarAllele"), "legacy/allele_table.csv")

    return {
        "allele_table":    allele_table,
        "gene_table":      gene_table,
        "diplotype_table": diplotype_table,
        "phenotype_table": phenotype_table,
    }

# ══════════════════════════════════════════════════════════════════════════════
# PHASE 3 — DIFF (uses pipeline/phase3.py)
# ══════════════════════════════════════════════════════════════════════════════

def _load_prev_allele_table() -> list:
    path = os.path.join(OUTPUT_DIR, "latest", "allele_table.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [dict(r) for r in csv.DictReader(f)]

_TABLE_KEY_FIELDS = {
    "gene_table":      ("Gene",),
    "diplotype_table": ("Gene", "Diplotype"),
    "phenotype_table": ("Gene", "Phenotype"),
}

def _load_prev_table(name: str) -> list:
    """Generic prev-run loader for tables that don't need schema translation."""
    path = os.path.join(OUTPUT_DIR, "latest", f"{name}.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [dict(r) for r in csv.DictReader(f)]

def _to_phase3_row(r: dict) -> dict:
    """Map display-schema row → phase3 internal schema (snake_case primary keys)."""
    return {
        "gene":           r.get("Gene", ""),
        "star_allele":    r.get("StarAllele", ""),
        "activity_score": r.get("ActivityScore", NA),
        "function":       r.get("Function", NA),
        "grch37_core":    r.get("GRCh37Core", NA),
        "grch37_tag":     r.get("GRCh37Tag", NA),
        "grch38_core":    r.get("GRCh38Core", NA),
        "grch38_tag":     r.get("GRCh38Tag", NA),
        "sv":             str(r.get("SV", False)),
    }


def _from_phase3_row(r: dict) -> dict:
    """Reverse: phase3 internal schema → display schema."""
    return {
        "Gene":          r.get("gene", ""),
        "StarAllele":    r.get("star_allele", ""),
        "ActivityScore": r.get("activity_score", NA),
        "Function":      r.get("function", NA),
        "GRCh37Core":    r.get("grch37_core", NA),
        "GRCh37Tag":     r.get("grch37_tag", NA),
        "GRCh38Core":    r.get("grch38_core", NA),
        "GRCh38Tag":     r.get("grch38_tag", NA),
        "SV":            r.get("sv", False),
    }


def run_phase3(allele_table: list) -> dict:
    log.info("═══ Phase 3: Diff ═══")
    prev = [_to_phase3_row(r) for r in _load_prev_allele_table()]
    curr = [_to_phase3_row(r) for r in allele_table]
    diff = compute_diff(prev, curr)
    log.info("  +%d added  ~%d updated  ?%d quarantined  (%.1f%% change rate)",
             diff.added_count, diff.updated_count, diff.quarantined_count,
             diff.change_fraction * 100)
    return {"diff": diff, "prev": prev}

def run_phase3_table(name: str, curr_rows: list) -> DiffResult:
    """
    Diff a non-allele table against its prior run for reporting/export only.

    Unlike allele_table, these tables are always fully rebuilt from source
    each run (see build_gene_table/build_diplotype_table/build_phenotype_table) —
    there's no accumulating dataset to merge into. So this diff feeds the
    update-only CSV export in Phase 4; it never gates or merges the write
    itself, and doesn't go through Checkpoint 1.
    """
    prev = _load_prev_table(name)
    diff = compute_diff(prev, curr_rows, key_fields=_TABLE_KEY_FIELDS[name])
    log.info("  [%s] +%d added  ~%d updated  ?%d quarantined",
             name, diff.added_count, diff.updated_count, diff.quarantined_count)
    return diff

# ══════════════════════════════════════════════════════════════════════════════
# CHECKPOINT 1 — uses pipeline/checkpoint1.py
# ══════════════════════════════════════════════════════════════════════════════

def run_checkpoint1(diff: DiffResult, anomaly_threshold: float) -> dict:
    log.info("═══ Checkpoint 1: Manual Review ═══")

    # Non-interactive CI bypass
    auto = os.environ.get("PROPEX_CHECKPOINT_AUTO", "").strip().upper()
    if auto in ("APPROVE", "RECOVER", "REJECT"):
        log.info("  Auto-resolved via PROPEX_CHECKPOINT_AUTO=%s", auto)
        if auto == "REJECT":
            return {"proceed": False, "reason": "rejected"}
        try:
            result = process_reviewer_response(
                auto,
                reviewer=os.environ.get("PROPEX_REVIEWER_EMAIL", "ci-auto"),
            )
        except Exception as exc:
            log.error("  Auto-response parsing failed: %s", exc)
            return {"proceed": False, "reason": f"auto_response_failed: {exc}"}
        log.info("  %s — strategy: %s",
                 result.status.value, result.resolution_strategy.value)
        return {
            "proceed": True,
            "strategy": result.resolution_strategy,
            "manifest_entry": build_manifest_entry(result),
        }

    quarantine_lines = "\n".join(
        f"  - {r.get('gene')} {r.get('star_allele')}"
        for r in diff.quarantined
    ) or "  (none)"

    prompt = (
        f"\nDiff Summary\n"
        f"  Added:       {diff.added_count}\n"
        f"  Updated:     {diff.updated_count}\n"
        f"  Quarantined: {diff.quarantined_count}\n"
        f"  Change rate: {diff.change_fraction:.1%}\n\n"
        f"Quarantined rows:\n{quarantine_lines}\n\n"
        f"Reply with:\n"
        f"  APPROVE  — apply changes, delete quarantined rows\n"
        f"  RECOVER  — apply changes, keep quarantined rows\n"
        f"  REJECT   — abort, nothing written\n"
    )
    log.info("%s", prompt)

    submitted = datetime.now(timezone.utc)

    while True:
        state = check_timeout(submitted)

        if state == TimeoutState.SUSPENDED:
            log.error("  24-hour timeout — entering SUSPENDED state.")
            return {"proceed": False, "reason": "suspended_24h"}

        if state == TimeoutState.REMINDER_DUE:
            log.warning("  12-hour mark passed — still awaiting response.")

        try:
            raw = input("Checkpoint 1 → ").strip()
        except EOFError:
            log.warning("  Non-interactive session — sleeping 60s.")
            time.sleep(60)
            continue

        if not raw:
            continue

        try:
            result = process_reviewer_response(raw, reviewer=os.environ.get("PROPEX_REVIEWER_EMAIL", ""))
        except ValueError as exc:
            log.warning("  %s — try again.", exc)
            continue

        if result.status == CheckpointStatus.REJECTED:
            return {"proceed": False, "reason": "rejected"}

        log.info("  %s — strategy: %s",
                 result.status.value, result.resolution_strategy.value)
        return {
            "proceed":        True,
            "strategy":       result.resolution_strategy,
            "manifest_entry": build_manifest_entry(result),
        }


# ══════════════════════════════════════════════════════════════════════════════
# PHASE 4 — WRITE OUTPUT FILES
# ══════════════════════════════════════════════════════════════════════════════

def _write_csv(rows: list, path: str, cols: list) -> None:
    """
    Atomic temp-write-then-move. `path` is the FINAL destination — this
    function derives its own ".tmp" working file internally. (Previously
    callers sometimes pre-appended ".tmp" to `path` themselves before
    calling this, producing a redundant "<path>.tmp.tmp" intermediate;
    callers now always pass the final path directly.)
    """
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        shutil.move(tmp, path)
    except Exception as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"CSV write failed {path}: {exc}") from exc


def _write_xlsx(rows: list, path: str, cols: list) -> None:
    """Atomic temp-write-then-move. `path` is the final destination."""
    if not _XLSX:
        log.warning("  openpyxl not installed — skipping %s", path)
        return
    tmp = path + ".tmp"
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(cols)
        for row in rows:
            ws.append([str(row.get(c, NA)) for c in cols])
        wb.save(tmp)
        shutil.move(tmp, path)
    except Exception as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"XLSX write failed {path}: {exc}") from exc

def _write_update_csv(diff: DiffResult, path: str, cols: list) -> None:
    """
    Write an update-only CSV: added + updated + quarantined(removed) rows,
    tagged with a _change_type column so downstream systems can upsert/delete
    in a single merge pass instead of diffing the full table themselves.
    """
    rows = ([dict(r, _change_type="added")   for r in diff.added] +
            [dict(r, _change_type="updated") for r in diff.updated] +
            [dict(r, _change_type="removed") for r in diff.quarantined])
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols + ["_change_type"], extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        shutil.move(tmp, path)
    except Exception as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"Update CSV write failed {path}: {exc}") from exc

def _archive_dir(base_archive: str) -> str:
    """
    Return today's archive subdir, appending a timestamp suffix on collision.
    e.g. data/archive/2026-05-29  or  data/archive/2026-05-29_143022
    """
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    candidate = os.path.join(base_archive, date_str)
    if not os.path.exists(candidate):
        return candidate
    # Collision — append timestamp
    ts = datetime.now(timezone.utc).strftime("%H%M%S")
    return os.path.join(base_archive, f"{date_str}_{ts}")


def _validate_output(path: str, expected_rows: int) -> None:
    """
    Validate written CSV by checking file size > 0 and row count matches.

    FIX: previously counted raw newlines (`sum(1 for _ in f) - 1`), which
    undercounts if any field contains an embedded newline inside quotes
    (e.g. a multi-line gene description or paralog list), producing a false
    validation failure on an otherwise-correct file. Uses csv.reader to
    count logical rows instead.
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise RuntimeError(f"Output validation failed — empty file: {path}")
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader, None)  # header
        actual = sum(1 for _ in reader)
    if actual != expected_rows:
        raise RuntimeError(
            f"Output validation failed — {path}: "
            f"expected {expected_rows} rows, got {actual}"
        )


def run_phase4(tables: dict, diffs: dict) -> dict:
    log.info("═══ Phase 4: Write Output Files ═══")
    for tname in ("allele_table", "gene_table", "diplotype_table", "phenotype_table"):
        if not tables.get(tname):
            raise RuntimeError(
                f"Refusing to write: {tname} is empty "
                f"(likely a failed source fetch) — latest/ left untouched"
            )

    latest_dir  = os.path.join(OUTPUT_DIR, "latest")
    archive_dir = _archive_dir(os.path.join(OUTPUT_DIR, "archive"))
    os.makedirs(latest_dir,  exist_ok=True)
    os.makedirs(archive_dir, exist_ok=True)

    specs = [
        ("allele_table",    tables["allele_table"],    ALLELE_TABLE_COLS),
        ("gene_table",      tables["gene_table"],      GENE_TABLE_COLS),
        ("diplotype_table", tables["diplotype_table"], DIPLOTYPE_TABLE_COLS),
        ("phenotype_table", tables["phenotype_table"], PHENOTYPE_TABLE_COLS),
    ]

    paths = {}
    for name, rows, cols in specs:
        csv_name  = f"{name}.csv"
        xlsx_name = f"{name}.xlsx"

        # Write straight to a staging temp file, validate, then move into
        # latest/ and copy into archive/. _write_csv/_write_xlsx manage
        # their own ".tmp" suffix internally — pass the final target path,
        # not a pre-suffixed one (see _write_csv docstring).
        staging_csv  = os.path.join(OUTPUT_DIR, csv_name)
        staging_xlsx = os.path.join(OUTPUT_DIR, xlsx_name)

        _write_csv(rows, staging_csv, cols)
        _validate_output(staging_csv, len(rows))
        _write_xlsx(rows, staging_xlsx, cols)

        latest_csv  = os.path.join(latest_dir,  csv_name)
        latest_xlsx = os.path.join(latest_dir,  xlsx_name)
        archive_csv = os.path.join(archive_dir, csv_name)

        shutil.move(staging_csv,  latest_csv)
        shutil.copy2(latest_csv, archive_csv)
        if os.path.exists(staging_xlsx):
            shutil.move(staging_xlsx, latest_xlsx)

        log.info("  ✓ %-22s %d rows → %s", name, len(rows), latest_csv)
        paths[name] = {"csv": latest_csv, "xlsx": latest_xlsx}

        # ── update-only export ────────────────────────────────────────────
        diff = diffs.get(name)
        if diff is not None:
            update_csv    = os.path.join(latest_dir,  f"{name}_updates.csv")
            update_archive = os.path.join(archive_dir, f"{name}_updates.csv")
            _write_update_csv(diff, update_csv, cols)
            shutil.copy2(update_csv, update_archive)
            log.info("  ✓ %-22s updates: +%d ~%d -%d → %s",
                     name, diff.added_count, diff.updated_count,
                     diff.quarantined_count, update_csv)
            paths[name]["updates_csv"] = update_csv

    return paths


# ══════════════════════════════════════════════════════════════════════════════
# MANIFEST
# ══════════════════════════════════════════════════════════════════════════════

def _write_manifest(manifest: dict) -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    tmp = MANIFEST_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    shutil.move(tmp, MANIFEST_PATH)
    log.info("  Manifest → %s", MANIFEST_PATH)


# ══════════════════════════════════════════════════════════════════════════════
# FULL PIPELINE
# ══════════════════════════════════════════════════════════════════════════════

def _create_github_issue(message: str) -> None:
    """Open a GitHub issue on Phase 2 validation failure. Skips quietly if not configured."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPO")  # "owner/name"
    if not token or not repo:
        log.warning("  GITHUB_TOKEN/GITHUB_REPO not set — skipping issue creation")
        return
    try:
        r = requests.post(
            f"https://api.github.com/repos/{repo}/issues",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github+json"},
            json={"title": "ProPEx Phase 2 validation failed", "body": message},
            timeout=30,
        )
        r.raise_for_status()
        log.info("  GitHub issue created: %s", r.json().get("html_url"))
    except Exception as exc:
        log.warning("  GitHub issue creation failed: %s", exc)


def run_pipeline(force: bool = False, anomaly_threshold: float = 0.5) -> None:
    """Lock wrapper: take the lock before any phase runs, always release it."""
    from pipeline import phase5
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    phase5.acquire_lock(OUTPUT_DIR)
    try:
        _run_pipeline(force, anomaly_threshold)
    finally:
        phase5.release_lock(OUTPUT_DIR)


def _run_pipeline(force: bool, anomaly_threshold: float) -> None:
    log.info("=" * 62)
    log.info("  ProPEx Pipeline — %s",
             datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    log.info("=" * 62)

    manifest: dict = {
        "run_timestamp": datetime.now(timezone.utc).isoformat(),
    }

    # ── Phase 0 ──────────────────────────────────────────────────────────────
    r0 = run_phase0(force=force)
    if not r0["proceed"]:
        log.error("Aborted at Phase 0: %s", r0["reason"])
        if r0["reason"] != "no_new_versions":
            manifest["status"]         = "aborted"
            manifest["failure_reason"] = r0["reason"]
            _write_manifest(manifest)
        return
    manifest["pharmvar_version"] = r0["pharmvar_version"]
    manifest["cpic_version"]     = r0["cpic_version"]

    # ── Phase 1 ──────────────────────────────────────────────────────────────
    r1 = run_phase1()
    if not r1["proceed"]:
        log.error("Aborted at Phase 1: %s", r1["reason"])
        manifest["status"]         = "aborted"
        manifest["failure_reason"] = r1["reason"]
        _write_manifest(manifest)
        return
    if r1["partial"]:
        log.warning("  Partial ingest — failed sources: %s", r1["errors"])
        manifest["partial_fetch"] = True

    try:
        pv_for_validation = [
            {
                "gene": r["Gene"],
                "star_allele": r["StarAllele"],
                "activity_score": r["ActivityScore"],
                "function": r["Function"],
            }
            for r in r1["pharmvar"]
        ]
        cpic_for_validation = [
            {
                "gene": r.get("genesymbol", ""),
                "star_allele": r.get("name", ""),
                "phenotype": r.get("clinicalfunctionalstatus") or r.get("functionalstatus") or "",
                "diplotype": r.get("name", ""),
            }
            for r in r1["cpic"].get("alleles", [])
        ]
        run_phase2_validation(pv_for_validation, cpic_for_validation,
                              github_issue_fn=_create_github_issue)

    except SchemaValidationError as exc:
        log.error("Phase 2 validation failed: %s", exc)
        manifest["status"] = "aborted"
        manifest["failure_reason"] = str(exc)
        _write_manifest(manifest)
        return

    # ── Phase 2 ──────────────────────────────────────────────────────────────
    r2 = run_phase2(r1["pharmvar"], r1["cpic"])

    # ── Phase 3 ──────────────────────────────────────────────────────────────
    r3   = run_phase3(r2["allele_table"])
    diff = r3["diff"]
    manifest["rows_added"]   = diff.added_count
    manifest["rows_updated"] = diff.updated_count
    # rows_removed is set after apply_diff (depends on strategy)

    gene_diff      = run_phase3_table("gene_table",      r2["gene_table"])
    diplotype_diff = run_phase3_table("diplotype_table", r2["diplotype_table"])
    phenotype_diff = run_phase3_table("phenotype_table", r2["phenotype_table"])

    # ── Checkpoint 1 ─────────────────────────────────────────────────────────
    cp1 = run_checkpoint1(diff, anomaly_threshold)
    if not cp1["proceed"]:
        log.error("Pipeline stopped at Checkpoint 1: %s", cp1["reason"])
        manifest["status"] = cp1["reason"]
        _write_manifest(manifest)
        return
    manifest["checkpoint_1"] = cp1["manifest_entry"]

    # Apply diff to allele table via phase3
    try:
        applied = apply_diff(r3["prev"], diff, cp1["strategy"], anomaly_threshold)
    except AnomalousChangeError as exc:
        log.error("Anomaly guard triggered: %s", exc)
        manifest["status"]         = "aborted"
        manifest["failure_reason"] = str(exc)
        _write_manifest(manifest)
        return

    manifest["rows_removed"]    = applied.rows_removed
    manifest["preserved_values"] = diff.preserved_values

    final_allele = [_from_phase3_row(r) for r in applied.dataset]

    # ── Phase 4 ──────────────────────────────────────────────────────────────
    output_tables = {
        "allele_table":    final_allele,
        "gene_table":      r2["gene_table"],
        "diplotype_table": r2["diplotype_table"],
        "phenotype_table": r2["phenotype_table"],
    }
    diffs = {
        "allele_table":    DiffResult(
            added=[_from_phase3_row(r) for r in diff.added],
            updated=[_from_phase3_row(r) for r in diff.updated],
            quarantined=[_from_phase3_row(r) for r in diff.quarantined],
        ),
        "gene_table":      gene_diff,
        "diplotype_table": diplotype_diff,
        "phenotype_table": phenotype_diff,
    }
    try:
        output_paths = run_phase4(output_tables, diffs)
    except RuntimeError as exc:
        log.error("Phase 4 failed: %s", exc)
        manifest["status"]         = "aborted"
        manifest["failure_reason"] = str(exc)
        _write_manifest(manifest)
        return

    manifest["outputs"] = output_paths
    from pipeline import phase5, checkpoint2

    try:
        branch = phase5.create_staging_branch(repo_path=".")

        # Persist the manifest BEFORE it's committed (spec: staged commit must
        # reflect the written run_manifest.json, not a stale one).
        _write_manifest(manifest)

        commit_sha = phase5.commit_to_staging(
            manifest,
            files=[p["csv"] for p in output_paths.values()]
                  + [p["updates_csv"] for p in output_paths.values() if "updates_csv" in p]
                  + [MANIFEST_PATH],
            repo_path=".",
        )
        manifest["commit_sha"] = commit_sha

        recipients_raw = os.environ.get("PROPEX_EMAIL_RECIPIENTS", "")
        recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
        if recipients:
            phase5.send_completion_email(manifest, recipients=recipients)
        else:
            log.warning("  PROPEX_EMAIL_RECIPIENTS not set — skipping completion email")
    except Exception as exc:
        log.error("Phase 5 failed: %s", exc)
        manifest["status"] = "aborted"
        manifest["failure_reason"] = str(exc)
        _write_manifest(manifest)
        return

    manifest["checkpoint_2"] = {
        "status": "pending_signoff",
        "signoff_by": None,
        "signoff_at": None,
        "notes": None,
    }
    _write_manifest(manifest)

    cp2_result = checkpoint2.process_signoff(
        staging_branch=branch,
        repo_path=".",
        latest_dir=os.path.join(OUTPUT_DIR, "latest"),
    )
    manifest["checkpoint_2"] = checkpoint2.build_manifest_entry(cp2_result)
    manifest["status"] = "complete"
    _write_manifest(manifest)

    log.info("=" * 62)
    log.info("  Pipeline complete → %s/", OUTPUT_DIR)
    for name, p in output_paths.items():
        log.info("  %-24s %s", name, p["csv"])
    log.info("=" * 62)

# ══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="ProPEx Pipeline")
    p.add_argument("--force", action="store_true",
                   help="Run even if versions are unchanged")
    p.add_argument("--anomaly-threshold", type=float, default=0.5,
                   help="Max change fraction before abort (default 0.5)")
    args = p.parse_args()
    run_pipeline(force=args.force, anomaly_threshold=args.anomaly_threshold)