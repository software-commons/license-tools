# CLI and offline data

## Installation and version selection

For an extracted portable installation, use Python 3.11 or newer. From the directory containing the launchers, run `./license-tools --version` on Unix or `.\license-tools.cmd --version` in Windows PowerShell. Restore the Unix executable bits with `chmod +x license-tools license-index` if your ZIP reader discarded them. For a local wheel installation place all three verified wheels in one directory and run the following in a clean virtual environment.

```sh
python -I -m pip install --no-index --find-links PATH_TO_WHEELS software-commons-license-tools==1.0.0.dev6
license-tools --dataset KNOWLEDGE.zip --dataset-sha256 DOCUMENT_SHA256 interpret
```

Compare the ZIP and software digests to a trusted external inventory before executing anything. The document digest is the SHA-256 of the canonical `knowledge.json`, distinct from the ZIP digest. Provide it from an independent record. The [tested source revisions](revisions.json) identify the interpreter and Index adapter. Use the detailed scope and edition in the returned evidence. An exception target may have multiple identifiers. Only the exact applicable base expression and conditions establish the scope of the observation.

`--dataset`, pinned portable reads and `interpret` for License Index replay the archived claims and bindings. Ordinary portable commands check the local files they use. Use `validate` for a full check. A valid archive remains an observation. It cannot authorize an installed license, establish legal suitability or supply a qualified recommendation.

## Choosing and resuming

For Choose and Generate, `--answers` accepts a JSON list of actions or an object with an `answers` list. If that object supplies `knowledge_revision` or `source_commit`, each supplied value must match the loaded snapshot. A mismatch stops the entire batch, including earlier interviews or drafts.

Use `--resume` with an intact session saved by the same command. Choose also recognizes a saved Choose session in `--answers` and rejects it if required fields are missing. Use `generate --from-choose FILE` to review Choose inputs alongside a draft. Earlier Choose results without a source commit still require a matching knowledge revision. A saved file cannot grant authority to an offline observation.

The `kind` prefix `generation-session-` identifies a Generate session. Both commands reject these files as action lists, and Choose cannot restore them as saved selections. Reopen the original file with the matching version of `generate --resume FILE`.

Removing or revising a prerequisite can suspend a follow-up. The session keeps the preference and its conditions. When the last applicable path closes, it discards any confirmation of a conflict or rejection of a grant for that follow-up. Reopening a path requires a fresh scope decision before that confirmation can exclude a candidate. Another active path keeps the existing decision in force.

Some earlier versions retained confirmations on suspended answers after removal. Such checkpoints fail validation. Preserve the original file, restart from the matching knowledge edition and enter the decisions again. Do not carry a confirmation over to a different context or edition.

## Development

From a License Tools source checkout with clean siblings at the [recorded revisions](revisions.json), run `python -I -B scripts/verify.py --index ../license-index --engine ../commons-engine`. This checks the source identities and assembles a temporary test installation. The portable application contains the runtime and reference material. Development scripts are available in the [License Tools repository](https://github.com/software-commons/license-tools).

## Commands

The command examples use the installed `license-index` compatibility entry point from License Tools. You can use `license-tools` with the same options. For an installed application, prefix source commands with `license-tools --root PATH_TO_INDEX` in place of `license-index`. Use `--dataset KNOWLEDGE.zip` for offline data or run the launchers inside the portable application. The Index source launcher is reserved for maintenance. See [installation and version selection](CLI.md#installation-and-version-selection).

In a source checkout, set `--policy PATH` to the root of the [pinned SCES checkout](https://github.com/software-commons/.github/tree/71bd4a3e651253ede1e4506e4db6781043ff4837) (`sces-v1.0.1`). To inspect the selected evidence for a pair, run `license-index compare MIT Apache-2.0 --policy PATH --detailed`. Without the policy, Compare in a source checkout uses provisional descriptions. In an adaptive offline ZIP, omit `--policy` to inspect archived observations.

Use the launcher from the project where you want to create a license file. Use `--output` with an explicit filename when invoking it from another directory. `text` writes source bytes to stdout. `add --dry-run` writes the preview to stdout. `--json` returns structured UTF-8 to stdout, including the representation, source and output checksums for text operations. CLI errors return exit code 1. Argument errors return 2. Successful calls return 0.

| Command | Result |
| --- | --- |
| `list`, `search QUERY` | List or search discovery candidates by name and ID, with each candidate's disposition. Use `--kind license`, `--kind exception`, `--kind other` or `--history` to focus lookup. |
| `show ID` | Machine-readable discovery record, upstream status, artifact locators and coverage information. |
| `show --qualified --policy PATH ID` | Look up an actively selected canonical entity by opaque ID, name or alias using the pinned SCES checkout. Returns the entity and incoming local relationships with their owning entity IDs. |
| `text ID` | Exact pinned bytes from the publisher package, or from a checksum-verified SPDX artifact. |
| `add ID` | Write only the selected LICENSE file, using an explicitly supported installation recipe. |
| `explain ID` | Brief, detailed and scenario-level provisional research with sources, where available. |
| `compare FIRST SECOND` | Show practical differences and material uncertainty. An edition can have version choices without findings on a particular activity. A gap on one side leaves that question open. Use `--detailed` for conditions and exceptions, `--legal` for permitted text and exact references, or `--json` for the machine report. |
| `compare FIRST SECOND --topics` | List available questions. Use `--find-topic TEXT` to search or `--attribute ID` to inspect a topic separately. |
| `compare FIRST SECOND --differences-only` | List attribute contrasts. Add `--json` for full findings, conditions and evidence in each retained row. Omitted counts distinguish matching findings, label changes, unresolved questions and missing evidence. Use `--attribute ID` to narrow the view or `--also FIRST SECOND` to add a pair. Use the full comparison for activity and version terms. |
| `compare FIRST SECOND --also THIRD FOURTH --json` | Compare independent pairs with the same loaded evidence. Repeat `--also` to add pairs. |
| `compare FIRST SECOND THIRD` | Retain the legacy provisional comparison for three or more positional identifiers. Pair-specific options require exactly two positional identifiers. |
| `sources ID` | Upstream location, byte fingerprints, archived discovery origins and explanation citations. |
| `coverage` | Report catalog, text, installation and research counts. A checkout with an active publication requires `--policy PATH` for checked selection counts. |
| `review-plan [ID ...]` | List provisional facets, source leads and draft fingerprints for [claim-by-claim review](https://github.com/software-commons/license-index/blob/3c6b6f3dabee56d0333a47b8e7c81a08fcd6d2cd/docs/PROFILE_QUALIFICATION.md). Add `--admission` to plan source and identity review for catalog candidates, including entries without a profile. |
| `expression EXPRESSION` | Parse SPDX 3.0.1 syntax and show unresolved document-local references. |
| `choose --policy PATH` | Interactive, evidence-qualified adaptive comparison of active canonical licenses. `--json` returns the current question, candidate tiers, and result. |
| `choose --policy PATH --profile-coverage` | Count terms and gaps by topic for the full active inventory. Use `--json` for the `by_attribute` breakdown. Run separately from answer files, sessions and filters. |
| `generate --policy PATH` | Interactive custom-license specification and qualified clause composition. `--json` previews the package and explicit unsupported provisions. `--context` supplies exact applicability for a machine replay. |
| `export --qualified --policy PATH` | Export the active qualification report, canonical entities and scoped claims using the pinned SCES checkout. |
| `--version` | Print the software version. |

See the [adaptive licensing guide](ADAPTIVE_LICENSING.md) for question semantics, JSON answers, package preview, installation and the offline snapshot. Choose and Generate require the pinned policy in a source checkout. An adaptive offline bundle can replay observations. It cannot issue a verified recommendation or authorize draft installation. A conditional finding still requires its conditions to hold. Missing evidence and textual silence leave the practical question open.

The text command prefers a bundled publisher file when available. The CLI verifies the admitted edition and SHA-256 before returning or installing a bundled file. Other SPDX-listed texts can be read from a local copy of the pinned upstream data via `--artifact-root PATH`. `--fetch` makes a single explicit request for the cataloged SPDX artifact and verifies its length and SHA-256 before emitting it. The catalog preserves identifiers for both active and deprecated entries. A deprecated identifier may have SPDX replacement advice in `show` and `sources`. Matching templates have their own artifact references. A generated text file may contain upstream matching markers, as observed for the I2P GPL Java exception, so use its representation label and provenance when deciding how to apply it.

The two PolyForm 1.0.0 recipes return the publisher's exact source Markdown with its original line wrapping. The six Creative Commons 4.0 International licenses use the publisher's English plain-text representation. Inspect `text --json` for the representation, source and digest.

`text GCC-exception-3.1` returns the exact `COPYING.RUNTIME` file from GCC 14.2.0 offline. Applying the exception requires the applicable GPLv3 grant and a notice on the runtime files. The installer accepts standalone license identifiers. [GCC 14.2.0 exception text](https://github.com/gcc-mirror/gcc/blob/04696df09633baf97cdbbdd6e9929b9d472161d3/COPYING.RUNTIME#L7-L14).

The installation command supports exact copies of Apache-2.0, EPL-1.0, and EPL-2.0, and both the `-only` and `-or-later` identifiers for GPL 1.0, GPL 2.0, GPL 3.0, and AGPL 3.0. For each GNU edition, the two identifiers select the same document bytes. State the version choice in a separate, authorized project notice and follow the edition’s application instructions for notices and headers. `add` writes a single file. Use `--output COPYING` for GNU’s conventional filename. [GNU GPLv1 application appendix](https://ftp.gnu.org/pub/gnu/Licenses/gpl-1.0.txt), [GNU application guidance with GPLv3 examples](https://www.gnu.org/licenses/gpl-howto.html).

For either EPL edition, identify the covered Program and its license separately and follow that edition’s §3 for notices and distribution. EPL 2.0’s Secondary License option has separate conditions in §3.2 and Exhibit A. [EPL 1.0](https://www.eclipse.org/org/documents/epl-1.0/EPL-1.0.txt), [EPL 2.0](https://www.eclipse.org/org/documents/epl-2.0/EPL-2.0.txt).

`add` can copy the exact publisher Plain Text for all six Creative Commons 4.0 International variants, as well as the CC0 1.0 Universal text. Use a separate authorized notice or dedication to identify the covered material and the exact instrument. Review the selected variant’s conditions before sharing material, particularly when the choice includes NonCommercial, NoDerivatives or ShareAlike. Set a distinct output path for documentation, data, or assets in a project with separately licensed code. Creative Commons recommends software-specific licenses for source code. Its CC0 guidance for software recommends a `COPYING` or `COPYING.txt` file and separate per-file notices. [Creative Commons application guidance](https://creativecommons.org/faq/#how-do-i-apply-a-creative-commons-license-to-my-material) · [Software guidance](https://creativecommons.org/faq/#can-i-apply-a-creative-commons-license-to-software) · [Publisher text rights](https://creativecommons.org/policies/#cc-licensing-statement) · [CC0 guidance](https://wiki.creativecommons.org/CC0_FAQ).

`add PolyForm-Noncommercial-1.0.0` and `add PolyForm-Small-Business-1.0.0` copy the pinned source Markdown unchanged. Use `--output LICENSE.md` for a Markdown filename. A separate authorized project notice can identify the covered software. When distributing the software, see the Notices section for the terms or official URL and any licensor-supplied `Required Notice:` lines. The permitted purposes and Small Business definition come from the selected license. [Noncommercial terms](https://polyformproject.org/licenses/noncommercial/1.0.0) · [Small Business terms](https://polyformproject.org/licenses/small-business/1.0.0) · [Publisher text rights](https://raw.githubusercontent.com/polyformproject/polyform-licenses/a2316cfa35d3947fdc5af4bcc1f321662bfd79d8/LICENSE.md).

For LGPL 2.0 and 2.1, `text` and `add` use the complete GNU document for the selected edition. The `-only` and `-or-later` identifiers for an edition share the same bytes. State the version choice in a separate authorized project notice, follow the application instructions at the end of the document, and check §6 for distribution of linked works. [GNU Library GPL 2.0](https://ftp.gnu.org/pub/gnu/Licenses/lgpl-2.0.txt), [GNU Lesser GPL 2.1](https://ftp.gnu.org/pub/gnu/Licenses/lgpl-2.1.txt).

GNU FDL 1.1, 1.2, and 1.3 each use one verbatim GNU document across their six current SPDX identifiers. Follow the edition’s Addendum for the covered document’s separate authorized notice. That notice states the version choice and identifies any Invariant Sections, Front-Cover Texts, and Back-Cover Texts. The generic identifiers leave those three features unspecified, `-invariants-` requires at least one, and `-no-invariants-` requires all three absent. Preserve the actual notice when redistributing an existing document. [GNU FDL 1.1](https://ftp.gnu.org/pub/gnu/Licenses/fdl-1.1.txt), [GNU FDL 1.2](https://ftp.gnu.org/pub/gnu/Licenses/fdl-1.2.txt), [GNU FDL 1.3](https://ftp.gnu.org/pub/gnu/Licenses/fdl-1.3.txt), [SPDX variant notes](https://spdx.org/licenses/GFDL-1.3-invariants-only.html).

`text LGPL-3.0-only` and `text LGPL-3.0-or-later` return the exact publisher supplement. `text GPL-3.0-only` returns the incorporated GPLv3 document. GNU recommends including both documents and separate licensing notices when applying LGPL 3.0. Run these commands from a directory you control. [GNU LGPL 3.0](https://ftp.gnu.org/pub/gnu/Licenses/lgpl-3.0.txt) · [GNU application guidance](https://www.gnu.org/licenses/gpl-howto.html#license-files).

```text
license-index add GPL-3.0-only --output COPYING
license-index add LGPL-3.0-only --gplv3-text COPYING --output COPYING.LESSER
```

The first command supplies the incorporated GPLv3 document. Choose `LGPL-3.0-only` or `LGPL-3.0-or-later` in the second command and state that choice in a separate authorized LGPL project notice. The second command checks the GPLv3 companion against the bundled publisher bytes before staging and rechecks it before publishing the supplement at a distinct path. The JSON result includes the verified companion path and SHA-256 in `gplv3_text`. `--dry-run` verifies the companion and emits the supplement preview. The two invocations publish completed files separately and refuse to overwrite by default. If `COPYING` already contains the exact GPLv3 text, start with the second command.

`text MPL-2.0` and `text MPL-2.0-no-copyleft-exception` use the pinned SPDX representation through `--artifact-root` or explicit `--fetch`. The two generated license files share the same body, including both exhibits. The SPDX entries display their separate standard headers. Inspect the actual covered files and their licensing history to identify the applicable notice. When distributing incompatible source under MPL 2.0, ensure the Exhibit B notice is attached to the source separately from its appearance in the common license document. [SPDX standard header](https://spdx.org/licenses/MPL-2.0.html), [SPDX Exhibit B header](https://spdx.org/licenses/MPL-2.0-no-copyleft-exception.html), [Mozilla MPL §10.4 and Exhibits A–B](https://www.mozilla.org/en-US/MPL/2.0/), [Mozilla MPL FAQ Q25](https://www.mozilla.org/en-US/MPL/2.0/FAQ/).

MIT's recipe takes the hash-verified SPDX generated plain text from `--artifact-root` or explicit `--fetch`. It accepts a single-line Unicode holder and an explicit four-digit year and changes only the designated notice line. A preview without MIT fields shows that line with placeholders. Use the recipe to create notices for material you are authorized to license and retain applicable notices on redistributed material. The CLI rejects incomplete pairs and rejects copyright fields for unchanged-copy recipes. [OSI MIT rendering](https://opensource.org/license/mit), [MIT representation and application research](https://github.com/software-commons/license-index/blob/3c6b6f3dabee56d0333a47b8e7c81a08fcd6d2cd/research/campaigns/educational-research.md#mit).

Only a single current license identifier can select an install recipe. With a compound expression or a standalone exception, inspect the source and determine the applicable documents first. Expression output describes syntax and referenced identities. The meaning of `WITH` depends on the identified exception and the relevant base instrument.

The output parent directory must exist. Linked paths, device names, traversal components and nonregular targets are rejected. The existing target can be previewed without modifying it. New output is published atomically without clobbering an existing entry. On POSIX, creation requires hard-link support in the selected directory. If the requested path changes during creation, the installer reports an error and gives the linked file's location when it can verify it. Forced replacement on Linux and macOS requires a readable existing file and filesystem support for atomic exchange. The installer checks the original bytes and metadata before and after exchange. Successful replacement preserves the previous file in private staging and reports its verified path as `preserved_output` in JSON. A conflict detected after exchange leaves the destination as it stands and retains the displaced entry in private staging. The error reports the verified recovery path when available and identifies the private staging directory otherwise.

On Windows, forced replacement first moves the opened regular file to a unique sibling name. The output path can be briefly absent before publication. If another writer occupies the path, the installer preserves that entry and reports the sibling path where the previous file remains. Use a directory you control for license installation.

Profiles and comparisons distinguish permissions, conditions, restrictions, sourced descriptions and questions with unresolved treatment. Patent silence, a blank approval field, and a missing explanation carry no affirmative legal finding. The guides provide educational context. Professional legal advice may be needed for applicability to a project or jurisdiction.
