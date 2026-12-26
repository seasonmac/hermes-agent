"""Exercise the approved controller constructor against an isolated ledger copy."""

from contextlib import ExitStack
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory


_HERE = Path(__file__).resolve()
_REPLAY = _HERE.parents[2] / "reproducibility" / "replay.py"
_SERVICE = "private_feishu_service.py"
_MARKER = "staged-constructor-complete"


def _run_constructor(package, scratch):
    config, policy = json.load(sys.stdin)
    source, work = scratch / "inputs", scratch / "work"
    guard = runpy.run_path(str(_REPLAY))["guard"]
    forbidden = guard(source, {"original_state": str(source / "unused-state"),
                               "original_database": str(source / "unused-db")}, package, work)
    sys.path.insert(0, str(package))
    import private_feishu_service as service

    if Path(service.__file__).resolve() != package / _SERVICE:
        raise ValueError("constructor did not load from the staged release")
    service.PrivateBridge(config, policy)
    runtime = package / "collab_runtime"
    for name, module in sys.modules.items():
        if name == "collab_runtime" or name.startswith("collab_runtime."):
            if not Path(module.__file__).resolve().is_relative_to(runtime):
                raise ValueError("runtime did not load from the staged release")
    if forbidden:
        raise ValueError("constructor attempted an operation outside its isolation boundary")
    print(_MARKER)


def verify_staged_constructor(snapshot, *, target_package_root: Path, python: Path, config: dict,
                              policy: dict, template_sha256: str | None = None) -> str:
    """Run only PrivateBridge initialization and require unchanged typed SQLite state.

    The caller binds the candidate tree and template to the approved release.
    The original SQLite path, template path and state directory are replaced
    with scratch paths in the subprocess. The offline replay guard denies
    network, child processes and filesystem access outside the frozen inputs
    and scratch. The result seals the cloned state, including schema and rows.
    """
    from field_legacy_cutover_guard import _ledger_pin, _state
    from field_legacy_reconciliation import _snapshot
    from prepare_activation import _pinned, _plain

    package = Path(target_package_root)
    python = Path(python)
    try:
        _plain(package, directory=True)
        _plain(package / _SERVICE)
        if not python.is_absolute() or not python.is_file():
            raise ValueError("staged controller interpreter must be an absolute executable path")
        original_template = Path(policy["template"])
        if template_sha256 is None:
            _plain(original_template, private=True)
            template_bytes = original_template.read_bytes()
        else:
            template_bytes = _pinned(original_template, template_sha256, private=True)
        with ExitStack() as resources:
            db = _snapshot(snapshot.reference, resources)
            if any(row[2] in ("virtual", "shadow") for row in db.execute("PRAGMA main.table_list")):
                raise ValueError("constructor preflight does not support virtual SQLite tables")
            before = _ledger_pin(db)
            raw = db.serialize()
        with TemporaryDirectory(prefix="hermes-e3-constructor-") as temp:
            scratch = Path(temp).resolve()
            source, work = scratch / "inputs", scratch / "work"
            source.mkdir(mode=0o700)
            work.mkdir(mode=0o700)
            clone, template = work / "ledger.sqlite", source / "template.json"
            for path, data in ((clone, raw), (template, template_bytes)):
                path.write_bytes(data)
                path.chmod(0o600)
            request = [
                dict(config, database=str(clone)),
                dict(policy, template=str(template), state_root=str(work / "state")),
            ]
            result = subprocess.run(
                [str(python), "-I", "-B", str(_HERE), str(package), str(scratch)],
                input=json.dumps(request, allow_nan=False).encode(), cwd=work,
                env={"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work), "TZ": "UTC"},
                capture_output=True, timeout=15, check=False,
            )
            if result.returncode != 0 or result.stdout != (_MARKER + "\n").encode():
                raise ValueError("staged controller constructor failed isolated preflight")
            _plain(clone, private=True)
            if _state(clone) != before:
                raise ValueError("staged controller constructor changed the sealed ledger state")
            return before
    except (AttributeError, KeyError, OSError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        raise ValueError("could not verify the isolated staged controller constructor") from error


if __name__ == "__main__":
    _run_constructor(Path(sys.argv[1]), Path(sys.argv[2]))
