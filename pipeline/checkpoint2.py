#pipeline/checkpoint2.py

def process_signoff(staging_branch, repo_path, latest_dir):
    return {"status": "pending_signoff", "signoff_by": None, "signoff_at": None,
            "notes": "stub: no sign-off performed"}

def build_manifest_entry(result):
    return result