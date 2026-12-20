import csv

def load_table(path):
    with open(path, newline="", encoding="utf-8") as f:
        return {(r["Gene"], r["StarAllele"]): r for r in csv.DictReader(f)}

# Adjust these to two actual archive folders from consecutive runs
prev = load_table(r"propex_output/archive/2026-09-27_164720/allele_table.csv")
curr = load_table(r"propex_output/archive/2026-10-03/allele_table.csv")

diffs_shown = 0
for key, curr_row in curr.items():
    prev_row = prev.get(key)
    if not prev_row:
        continue
    changed_cols = {
        col: (prev_row.get(col), curr_row.get(col))
        for col in curr_row
        if prev_row.get(col) != curr_row.get(col)
    }
    if changed_cols:
        print(f"{key}: {changed_cols}")
        diffs_shown += 1
    if diffs_shown >= 15:
        break