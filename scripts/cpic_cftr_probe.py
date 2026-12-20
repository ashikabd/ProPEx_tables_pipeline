import requests
r = requests.get("https://api.cpicpgx.org/v1/sequence_location",
                  params={"genesymbol": "eq.CFTR", "limit": 300})
rows = r.json()
targets = {"2789+5G->A", "3272-26A->G", "3849+10kbC->T", "711+3A->G"}
for row in rows:
    if row["name"] in targets:
        print(row)
print(f"{len(rows)} total CFTR rows fetched")