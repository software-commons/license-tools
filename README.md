# Software Commons License Tools

Search a license catalog, compare editions, interview project contributors about their requirements, prepare a draft or install a verified copy of a license. The tools run locally in a terminal and expose the same workflows as Python classes.

**Development build 1.0.0.dev6.** See the [exact source revisions](docs/revisions.json) for the tested combination and the [Software Commons knowledge architecture](https://github.com/software-commons/.github/blob/main/docs/KNOWLEDGE_ARCHITECTURE.md) for project scope.

## Install

Use Python 3.11 or newer and Git. Start in a checkout of this application. Prepare full sibling checkouts with the following commands. A short path with long filename support is useful on Windows.

```sh
git clone https://github.com/software-commons/commons-engine.git ../commons-engine
git -C ../commons-engine checkout --detach 952e8911911aaa45cebe2c49ef5007d22978e91f
git clone -c core.longpaths=true https://github.com/software-commons/license-index.git ../license-index
git -C ../license-index checkout --detach 3033daa6e6edb54ed4ca6e61ed7bb1dc688dd997
python -m venv .venv
. .venv/bin/activate
python -I -m pip install setuptools==80.9.0 wheel==0.45.1
python -I -m pip wheel --no-index --no-build-isolation --no-deps ../commons-engine ../license-index . -w ../wheels
python -I -m pip install --no-index --find-links ../wheels software-commons-license-tools==1.0.0.dev6
license-tools --version
license-tools --root ../license-index show MIT --json
```

On Windows activate with `.venv\Scripts\Activate.ps1` in PowerShell. An offline user with the three approved wheels only needs the installation step and a local data product. Verify each wheel and the dataset against a trusted inventory before use. With an existing Python installation, `python -I -B -m license_tools` runs the application. No service is needed.

## Pick a data source

| Source | Invocation | Evidence available |
| --- | --- | --- |
| Full Index checkout | `license-tools --root PATH_TO_INDEX COMMAND` | Discovery data. For live assessment use the current pinned SCES policy and complete source history. |
| Data-only ZIP or directory | `license-tools --dataset KNOWLEDGE.zip COMMAND` | A complete package check and explicitly unverified offline observations. |
| Portable installation | `./license-tools COMMAND` or `.\license-tools.cmd COMMAND` | Bundled engine, adapter, application and observations. The local commands verify the files they use. |

Use `--dataset-sha256 SHA256` before the command to pin the canonical knowledge document. Supply the digest from an independent inventory. It differs from the ZIP checksum. The License Index adapter reconstructs the scoped observations from the attached claims and mappings for `--dataset`, `interpret` and all portable calls on a packaged dataset. Use `validate` to check a portable installation and verify the software separately before running it. A checksum cannot supply independent authority.

The installed `license-index` alias preserves the original command syntax with an explicit data source. The portable distribution includes both launcher names. The source Index launcher is now for maintenance. Historical archives retain their original programs and are replayed with their original versions.

## Replaying a development edition

Since dev5, the application can display a version choice even when an edition has no corresponding activity findings. A missing finding leaves that point open. The [dev4 snapshot](https://github.com/software-commons/license-tools/tree/6069ecad76216fb40862e3809494d97e025893b9) retains the previous behavior.

The dev6 wheels select Commons Engine 1.2.0 and the Index adapter with policy 1.2.0. The expected canonical knowledge digest for License Index 0.2.107-rc2 is `e7b43620f248b544651477b8fc2031d766d63ae42ba9a5ba700105d77aa8b346`. This pin identifies one development build. The [previous RC1 setup](https://github.com/software-commons/license-tools/tree/9197a8bafa50cfee235cb9a271fc6e5a1db97103) remains available for historical comparison. Its expired review cannot support current use. Independent approval, selected scope and freshness still govern what can be concluded. For an earlier session keep the matching application, domain adapter, interpreter, data and answers together. The [earlier dev1 combination](https://github.com/software-commons/license-tools/tree/c16760a53c9de196eaa6228f7d03fca99fd2a041) carries its own dependency pins.

The application collects user choices and writes files. It imports the public names of the two dependencies. Its session subclasses use protected adapter methods at the exact tested revision. Run `scripts/verify.py` after changing any pin. The packaged installation tests also exercise rejection of altered data.

## Compare and inspect offline

Build `knowledge.zip` with the [Index instructions](https://github.com/software-commons/license-index/blob/3033daa6e6edb54ed4ca6e61ed7bb1dc688dd997/README.md#build-and-check-the-dataset), or use a verified local copy. Use a new output path.

```sh
license-tools --dataset ../knowledge.zip interpret
license-tools --dataset ../knowledge.zip interpret classify --input '{"id":"MIT","kind":"license","lifecycle":"active"}'
license-tools --dataset ../knowledge.zip bundle ../portable.zip
```

Extract the portable ZIP to a fresh directory. In that directory run the following commands. If needed on Unix, restore executable permissions on the launchers with `chmod +x license-tools license-index`. For Windows use `.\license-tools.cmd`.

```sh
./license-tools search Apache
./license-tools show GPL-2.0+ --json
./license-tools compare MIT Apache-2.0 --attribute patent_grant
./license-tools compare MIT Apache-2.0 --detailed
./license-tools compare MIT Apache-2.0 --differences-only --json
./license-tools compare MIT Apache-2.0 --legal
./license-tools sources MIT --json
./license-tools expression "GPL-2.0-only WITH Classpath-exception-2.0"
./license-tools add Apache-2.0 --output ../LICENSE --dry-run
./license-tools choose --json
./license-tools generate --json
```

Always check the applicable edition, specific work and actual conditions. `--legal` shows only permitted passages and references. The text reader verifies bytes. Some editions require a local pinned SPDX data archive or explicit `--fetch`. Preview before writing. Confirm the target path and use `--force` only for intentional replacement. See the [command reference](docs/CLI.md) for companion texts, attribution and installation limits.

## Live selection and drafting

For a full checkout, prepare the [pinned validation environment](https://github.com/software-commons/license-index/blob/3033daa6e6edb54ed4ca6e61ed7bb1dc688dd997/README.md#development). Use the policy checkout at `71bd4a3e651253ede1e4506e4db6781043ff4837`. Preserve Git history and the original source files. Use an absolute path if working outside the repositories.

```sh
license-tools --root ../license-index choose --policy ../policy --save-session answers.json
license-tools --root ../license-index choose --policy ../policy --resume answers.json
license-tools --root ../license-index compare MIT Apache-2.0 --policy ../policy --json
license-tools --root ../license-index generate --policy ../policy
```

Choose asks questions, records requirement strength and revises the shortlist. Inspect ties, alternatives, scope and missing evidence before deciding. Generate uses the available clauses, prerequisites and approved wording for the requested scope. A generated document remains a custom draft. It has no automatic SPDX identity, external recognition, guarantee of legal effect or compatibility. Missing wording, unresolved conditions or stale evidence can block installation. Offline observations cannot authorize a recommendation or a draft.

Use [workflows](docs/WORKFLOWS.md) for short examples. The [full guide](docs/ADAPTIVE_LICENSING.md) covers command grammar, answer files, revision history, comparison evidence, draft assembly, installation and benchmarks. The portable copy is under `tools/license_tools/manual`.

## Development

With the installed wheels and pinned source checkouts, run the integration suite from this repository. The verifier checks both commit identities and creates a private temporary clone. It copies the application, interpreter, selected fixtures and the isolated bootstrap there. Source checkouts remain unchanged. For the optional schema checks install the packages in the pinned policy's `tools/sces/requirements.txt`.

```sh
python -I -B scripts/verify.py --index ../license-index --engine ../commons-engine
```

Use [the CI workflow](.github/workflows/application.yml) for two independent wheel builds and a portable smoke test. Set `SOURCE_DATE_EPOCH=1704067200` in the environment for repeatable wheels with the same toolchain. Run `scripts/installed.py --help` in the installed environment for paths. The data-only ZIP, the portable application, the three wheels and evidence authorization are distinct artifacts. Do not distribute a development build as a certified release.

## Contributions and rights

Submit application and session changes here with integration tests. Submit knowledge corrections upstream through the evidence process. A new engine primitive belongs in Commons Engine. Review the [API and maintenance guide](docs/DEVELOPMENT.md) before changing dependencies, session formats or release behavior.

Credit **Software Commons License Tools contributors** and preserve individual and upstream credits. [Apache License 2.0](LICENSE) covers the original code and tests. [CC BY 4.0](DATA-LICENSE) covers the original manuals and data. The wheel includes both licenses, the [notice](NOTICE) and the [attribution guide](ATTRIBUTION.md). Apply each license to its own material.

In portable copies, keep these files under `tools/license_tools/` and the Commons Engine license and notice under `tools/commons_engine/`. Keep the launcher notice and the Index license at the archive root. Separately supplied datasets and publisher texts retain their own provenance, permissions and limitations.
