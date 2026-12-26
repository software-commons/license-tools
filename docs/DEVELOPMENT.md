# Application interfaces and release checks

## Responsibilities

The dependency chain is one-way. License Tools calls the License Index adapter and Commons Engine. The adapter also calls the interpreter. The interpreter imports neither repository. The data ZIP carries no application code.

| Interface | Responsibility |
| --- | --- |
| `commons_engine.Engine.open`, `describe`, `run` | Read a checked local edition, inspect declared operations and run one typed request. A compatible new operation works through `interpret`. |
| `license_index.product.open_product` | Return the engine, verified attachments and canonical document. Check the schema, selection inventory and the projection derived from the attached observations. |
| `license_index.knowledge.load_knowledge` | Load the full contextual snapshot and provenance from an explicit `Catalog` and policy path. An archived catalog uses `None` for the policy. |
| `license_tools.selection_engine.SelectionSession` | Apply answers, revise requirements, show ties and alternatives, and request comparisons from the Index adapter. |
| `license_tools.generation_engine.GenerationSession` | Manage draft intent, configuration, preview and the evidence and installation gates. |
| `license_tools.index.main` | Process the compatibility CLI. `python -I -B -m license_tools` selects the current application name. |

```python
from pathlib import Path
from license_index.knowledge import load_knowledge
from license_index.records import Catalog
from license_tools.selection_engine import SelectionSession

catalog = Catalog(Path("../license-index"))
snapshot, provenance = load_knowledge(catalog, Path("../policy").resolve())
session = SelectionSession(snapshot)
session.answer("use_software", "permit", strength="mandatory")
result = session.result()
snapshot.require_current_selection()
print(result["status"])
```

Re-check the live selection at the point of use. Use the CLI for safe file placement. Treat a saved interview as user inputs and choices. Never restore authority from saved outcomes. One batch may reuse a single validated selection for separate interviews. Evidence changes, changed inputs, withdrawal or expiration require a fresh evaluation. The state of a historical session belongs to its original edition and source. See [replay and generation examples](ADAPTIVE_LICENSING.md).

## Compatibility

The version of this application, the pinned code dependencies, the dataset identity, common contract, schema and rule editions are distinct. Public commands and documented JSON fields are compatibility surfaces. Give incompatible changes a new major edition, describe the migration and keep replay fixtures at the old pins. Additive functionality needs representative old and new input tests. A release correction needs a new immutable artifact, hashes and review. The legacy `license-index --version` retains the discovery format's version string. Check `license-tools --version` for the application edition.

## Review checklist

1. Check a clean checkout with the interpreter and Index commits in [revisions.json](../revisions.json). When changing either pin, update the source workflow and the installation examples in the same PR. Review migrations separately from changes to knowledge. Retain exact source and dependency revisions.
2. Run [the integration suite](../scripts/verify.py) on Linux, Windows and macOS. Check platform skips. Exercise both installed launchers and a new portable installation outside the repository. Never import executable files from a dataset.
3. Reproduce three wheels from the specified build versions, install with network access disabled and verify [the installed commands](../scripts/installed.py). Compare both portable archives, replay historical sessions and verify tamper and unsupported-input failures.
4. Confirm the upstream evidence and policy pins, validity, independent acceptance and product limitations. An archived selection conveys no new authority. Review new supporting terminology and factual mappings in the Index first. Use [the organization rules](https://github.com/software-commons/.github/tree/352adb420c9ab828152de38b939b110aaab925ad/docs).
5. Record the final commit, build tools, Python version, wheel hashes, exact dataset and document digests, application archive digest, test counts, skipped cases and remaining limitations. Use normal PR review and branch controls. A release tag or public artifact requires its separate authorization.
