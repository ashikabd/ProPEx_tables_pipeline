"""
Diagnostic: verify the production SV-exclusion fix in fetch_clinvar_gene_regions()
actually removes the large structural-variant records that were contaminating
gene-region spans, by reusing the EXACT _CLINVAR_SV_TYPES exclusion clause and
_eutils_request helper the production code uses.
"""
import sys, os, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "propex_tests"))

# Reuse the EXACT production constant and request helper — no reinvented logic.
from propex_pipeline import _CLINVAR_SV_TYPES, _eutils_request

GENES = ["F5", "CYB5R3", "CHRNA3", "HMGCR"]

def _sv_exclusion_clause() -> str:
    """Same NOT(...) clause the production query-level fix adds to the esearch term."""
    return "NOT (" + " OR ".join(_CLINVAR_SV_TYPES) + ")"


def esearch_ids(gene: str, exclude_sv: bool) -> set:
    term = f"{gene}[gene]"
    if exclude_sv:
        term += " " + _sv_exclusion_clause()
    data = _eutils_request(
        "GET", "esearch.fcgi",
        params={"db": "clinvar", "term": term, "retmax": 2000, "retmode": "json"},
    )
    return set(data.get("esearchresult", {}).get("idlist", []))


def fetch_coords(ids: set) -> dict:
    """Returns {"37": [(start, stop), ...], "38": [...]}"""
    coords = {"37": [], "38": []}
    ids = sorted(ids)
    for i in range(0, len(ids), 100):
        data = _eutils_request(
            "GET", "esummary.fcgi",
            params={"db": "clinvar", "id": ",".join(ids[i:i + 100]), "retmode": "json"},
        )
        docs = data.get("result", {})
        for uid, doc in docs.items():
            if uid == "uids" or not isinstance(doc, dict):
                continue
            for vset in doc.get("variation_set") or []:
                for loc in vset.get("variation_loc") or []:
                    asm = loc.get("assembly_name", "")
                    key = "37" if asm == "GRCh37" else "38" if asm == "GRCh38" else None
                    if not key:
                        continue
                    try:
                        start = int(loc.get("start"))
                        stop = int(loc.get("stop"))
                    except (TypeError, ValueError):
                        continue
                    coords[key].append((start, stop))
    return coords


def span(coords: list):
    if not coords:
        return None
    lo = min(c[0] for c in coords)
    hi = max(c[1] for c in coords)
    return f"{lo:,}-{hi:,} ({hi - lo:,} bp)"


for gene in GENES:
    print(f"\n=== {gene} ===")

    raw_ids = esearch_ids(gene, exclude_sv=False)
    time.sleep(0.4)
    filtered_ids = esearch_ids(gene, exclude_sv=True)
    time.sleep(0.4)

    excluded_ids = raw_ids - filtered_ids
    print(f"raw ClinVar record IDs        : {len(raw_ids)}")
    print(f"excluded by production filter : {len(excluded_ids)}")
    print(f"remaining after filter        : {len(filtered_ids)}")

    raw_coords = fetch_coords(raw_ids)
    time.sleep(0.4)
    filtered_coords = fetch_coords(filtered_ids)
    time.sleep(0.4)

    for build in ("37", "38"):
        print(f"  GRCh{build} raw span      : {span(raw_coords[build])}")
        print(f"  GRCh{build} filtered span : {span(filtered_coords[build])}")