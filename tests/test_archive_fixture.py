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


def link_discovery(root, entity, claims):
    """Give a synthetic archived license a real, independently checkable ledger link."""
    from license_index.qualification import _binding_specs, _canonical

    key = "44444444444444448444444444444444"
    origin = {"kind": "publisher", "identifier": "Fixture-1", "name": entity["name"],
              "source": "https://example.invalid/fixture"}
    path = root / "registry" / "candidates" / key[:2] / (key + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode({"id": key, "origin": origin, "history": [],
                             "disposition": "retained", "reason": "Test fixture"}))
    digest = sha256(_canonical({"candidate_id": key, "origin": origin})).hexdigest()
    entity["candidate_ids"] = [key]
    entity["crosswalks"] = [{
        "origin": origin["source"], "revision": "sha256:" + "b" * 64, "key": origin["identifier"],
        "claim": {"kind": "claim", "id": "fixture-crosswalk", "revision": 1},
        "scope": {"discovery-origin": "sha256:" + digest}}]
    _, (ref, predicate, value, scope) = _binding_specs(entity)
    claims.append({"claim": {**claims[-1]["claim"], **ref, "predicate": predicate,
                             "value": value, "scope": scope, "statement": "Synthetic crosswalk."},
                   "dependencies": []})
