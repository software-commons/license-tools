"""Synthetic one-part archive records used only by the offline reader tests."""

from hashlib import sha256
import json

from license_index.qualification import POLICY_DIGEST
from license_index.records import encode


def archive_fixture(files):
    claims_path = "licensing/selected-claims-v1.json"
    manifest_path = "licensing/qualified-snapshot-manifest-v1.json"
    rows = sorted(json.loads(files[claims_path]), key=lambda row: row["claim"]["id"])
    manifest = json.loads(files[manifest_path])
    release = manifest["release"]
    files[claims_path] = encode(rows)
    manifest["selected_claims_sha256"] = sha256(files[claims_path]).hexdigest()
    files[manifest_path] = encode(manifest)
    part = (json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    files["selection/qualification.json"] = encode({
        "repository": "software-commons/license-index", "dataset": "license-index",
        "release": release, "source_commit": manifest["source_commit"], "synthetic": False,
        "outcome": "structure-and-recorded-review-qualified", "policy_sha256": POLICY_DIGEST,
        "coverage": {"selected": len(rows)},
        "claims": [{k: row["claim"][k] for k in ("kind", "id", "revision")} for row in rows],
        "artifacts": [{"path": f"sces/releases/{release}/claims.json", "sha256": sha256(part).hexdigest()}],
    })
