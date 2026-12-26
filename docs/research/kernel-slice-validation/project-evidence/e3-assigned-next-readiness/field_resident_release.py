"""Seal only reviewed resident sources on the frozen 4f21 v5 worker release."""

from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from activate_controller import _file, _sync
from prepare_activation import KIT, RELEASE, _pinned, _plain


BASE_ARCHIVE = "646cb6a4076c0a9cc5c32350b81e8bbf1b08a1f9c7e5807fc0c69383473d9feb"
RESIDENT_OVERLAY = frozenset({
    "private_feishu_service.py", "private_field_admission.py", "private_resident_witness.py",
})


def _restore_sources(kit, base, work):
    output = work / "rebuilt"
    with redirect_stdout(StringIO()):
        kit["build"](SimpleNamespace(source=base, release=RELEASE, output=output))
    tree = output / RELEASE
    lock = json.loads((base / "source-lock.json").read_bytes())
    if len(lock["files"]) != 96 or lock["source_archive_sha256"] != BASE_ARCHIVE:
        raise ValueError("unexpected frozen 4f21 archive")
    for source, item in lock["files"].items():
        raw = (tree / item["package_path"]).read_bytes()
        if sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("rebuilt source differs from frozen 4f21 mapping")
        path = work / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return lock


def seal_resident_release(output, overlay):
    """Create one fresh reproducible source archive; the input pins confer no rollout approval."""
    output = Path(output)
    _plain(output.parent, directory=True)
    if set(overlay) != RESIDENT_OVERLAY:
        raise ValueError("resident overlay must contain just the three reviewed sources")
    reviewed = {name: _pinned(Path(path), pin) for name, (path, pin) in overlay.items()}
    kit = runpy.run_path(str(KIT / "rebuild.py"))
    with TemporaryDirectory(prefix="hermes-e3-source-seal-") as temporary:
        work = Path(temporary).resolve()
        base = _restore_sources(kit, KIT / "releases" / RELEASE[:8], work)
        for name, raw in reviewed.items():
            (work / (kit["HERMES"] + name)).write_bytes(raw)
        sources = kit["entries"](work / "hermes-agent", work / "collaboration-runtime")
        mapped = {kit["layout"](name): raw for name, raw in sources.items()}
        if len(sources) != 98 or len(mapped) != 98:
            raise ValueError("resident source inventory differs from exact 4f21 overlay")
        release = kit["tree_digest"](mapped)
        staged = work / "archive"
        with redirect_stdout(StringIO()):
            kit["capture"](SimpleNamespace(hermes=work / "hermes-agent", runtime=work / "collaboration-runtime",
                                           output=staged, release=release))
        markers = (staged / "source-lock.json").read_bytes()
        lock = json.loads(markers)
        for name, item in base["files"].items():
            if item["package_path"] not in RESIDENT_OVERLAY and lock["files"].get(name) != item:
                raise ValueError("resident release altered a frozen worker or runtime file")
        archive = (staged / lock["source_archive"]).read_bytes()
        output.mkdir(mode=0o700, exist_ok=False)
        _file(output / lock["source_archive"], archive, accept_matching=False)
        _file(output / "source-lock.json", markers, accept_matching=False)
        _sync(output.parent, directory=True)
    return {"base_release": RELEASE, "release": release, "source_archive_sha256": lock["source_archive_sha256"],
            "source_archive": lock["source_archive"], "source_lock_sha256": sha256(markers).hexdigest(),
            "files": len(mapped)}
