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
        "dataset_version": "0.0.1-test",
        "policy": "SCES-1.0", "schema_version": "1.0.0", "scope": "Synthetic fixture",
        "review_kind": "separate-codex-executions", "limitations": ["Fixture only"], "exclusions": [],
        "research_cutoff": "2026-01-01T00:00:00Z", "evaluated_at": "2026-01-01T00:00:00Z",
        "selection_sha256": "a" * 64, "inputs_sha256": "b" * 64,
        "gates": {"A": "structural-pass", "B": "admissibility-pass", "C": "recorded-review-pass",
                  "D": "recorded-scientific-controls-pass", "E": "artifact-integrity-pass"},
        "verifications": [
            {"record": {"kind": "verification", "id": f"fixture-{i}-{phase}", "revision": 1},
             "phase": phase, "execution": "fixture-" + phase, "result": "supported",
             "record_sha256": sha256(f"{i}-{phase}".encode()).hexdigest()}
            for i in range(len(rows)) for phase in ("research", "independent-review")],
        "coverage": {"selected": len(rows), "registered": len(rows),
                     "dependencies": max(1, sum(len(row["dependencies"]) for row in rows))},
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
