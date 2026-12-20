"""
Diagnostic: check ClinVar's own 'genes' field for reliable per-gene strand,
reusing the production SV-exclusion filter so we don't pick up giant
CNV/syndromic records that happen to overlap the target gene.
"""
import sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "propex_tests"))

from propex_pipeline import _eutils_request, _CLINVAR_SV_TYPES

GENES = ["F5", "CYB5R3", "CHRNA3", "HMGCR"]


def check_clinvar_gene_strand(gene: str):
    print(f"\n=== {gene} ===")

    sv_exclusion = "NOT (" + " OR ".join(_CLINVAR_SV_TYPES) + ")"
    data = _eutils_request(
        "GET", "esearch.fcgi",
        params={"db": "clinvar", "term": f"{gene}[gene] {sv_exclusion}",
                "retmax": 20, "retmode": "json"},
    )
    ids = data.get("esearchresult", {}).get("idlist", [])
    if not ids:
        print("  No non-SV ClinVar records found")
        return

    data = _eutils_request(
        "GET", "esummary.fcgi",
        params={"db": "clinvar", "id": ",".join(ids), "retmode": "json"},
    )
    docs = data.get("result", {})

    strands_seen = set()
    checked = 0

    for uid in ids:
        doc = docs.get(uid)
        if not isinstance(doc, dict):
            continue

        obj_type = doc.get("obj_type", "")
        genes_field = doc.get("genes") or []

        # Skip anything not a simple point-ish variant, and skip records
        # where the target gene isn't the PRIMARY (first-listed) gene —
        # that's the signature of "incidentally overlaps" vs "is about".
        if len(genes_field) > 3:
            continue  # still overlaps too many genes — likely a residual CNV
        if not genes_field or genes_field[0].get("symbol") != gene:
            continue

        strand = genes_field[0].get("strand")
        print(f"  uid={uid}  obj_type={obj_type}  genes_count={len(genes_field)}  "
              f"title={doc.get('title', '')[:60]}")
        print(f"    -> {gene} strand = {strand}")
        strands_seen.add(strand)
        checked += 1
        if checked >= 5:
            break

    if not strands_seen:
        print("  No clean single/few-gene record found for this gene")
    elif len(strands_seen) > 1:
        print(f"  *** INCONSISTENT: saw {strands_seen} across records ***")
    else:
        print(f"  Consistent: {gene} = {strands_seen.pop()}")


for gene in GENES:
    check_clinvar_gene_strand(gene)