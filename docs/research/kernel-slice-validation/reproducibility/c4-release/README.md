# C4 source kit

Release tree `18391148ce6dd227385c0d2a4c471e3af59fd9fda68cbae45a416a2d6243812e` contains 35 files. Eighteen files cover the advisory worker, controller transport, receipt verifier, Router, authorized commands, GitHub source observer and handoff dependencies. The other 17 files cover the imported collaboration-runtime v6 modules and `schema.sql`. The lock records each original path, packaged path and SHA-256. [Source lock](source-lock.json) · [Rebuild evidence](rebuild-proof.json)

## Rebuild offline

Keep this directory next to the existing `rebuild.py`. Run from `reproducibility`, using an empty temporary home and a fresh output directory. The build uses the Python standard library. [Existing builder](../rebuild.py)

```sh
repro=$(pwd -P)
work=$(mktemp -d)
mkdir "$work/home"
release=18391148ce6dd227385c0d2a4c471e3af59fd9fda68cbae45a416a2d6243812e
env -i HOME="$work/home" PATH=/usr/bin:/bin /path/to/python3.14 -I -B "$repro/rebuild.py" build \
  --source "$repro/c4-release" --release "$release" --output "$work/out"
```

The package is at `$work/out/$release`. For isolated imports, put that directory first on `sys.path` and supply the independently provisioned Hermes Core root for `hermes_constants`. The worker uses the configured Hermes environment for `run_agent.AIAgent`, `hermes_cli.env_loader` and `httpx`. The verification used CPython 3.14.9 and SQLite 3.53.1 on macOS arm64. [Rebuild evidence](rebuild-proof.json)

The packaged authority checks require separately provisioned operator approval, a provider credential and capability contract, a pinned offline token counter, and host containment. A field source observation also needs the authorized v6 ledger and original evidence. The kit contains code and SQLite schema only. Field deployment and E3 release pins have their own authorization and artifacts.

## Independent verification

Two independent clean views ran 58 fixture tests across five files from the rebuilt release. The controller and sealed subprocess worker used synthetic HTTP under a macOS policy that denied inbound and outbound network access and reads from both development roots. The source observer test used the rebuilt files and an explicitly copied Hermes Core constants module. Another disposable ledger migrated from the sealed v5 release to v6, preserving its ordinary Mission, original attempt, reserve, and events. The v5 Store rejected the upgraded ledger without changing its bytes. [Integration and migration proof](local-integration-proof.json)

## Recapture from authoring roots

The integration files are pinned by content against the Hermes checkout, and the adjacent collaboration-runtime source has no Git metadata. The capture lists the paths used by C4 and reuses the existing deterministic ZIP and lock writer. The approved digest must match before a recapture is written. Use an empty recapture directory. [Capture inventory and command](capture.py)

```sh
/path/to/python3.14 -I -B "$repro/c4-release/capture.py" \
  --hermes /path/to/hermes-agent --runtime /path/to/collaboration-runtime \
  --release "$release" --output "$work/recapture"
cmp "$work/recapture/source-lock.json" "$repro/c4-release/source-lock.json"
archive=source-bdd0e4b21ab5d4ebdec0efbea3a9c0b22ee52d2e8f7d85e89289f27494ae7f17.zip
cmp "$work/recapture/$archive" "$repro/c4-release/$archive"
```
