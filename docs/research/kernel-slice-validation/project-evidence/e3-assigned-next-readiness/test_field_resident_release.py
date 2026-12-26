"""Check the resident source archive preserves its exact frozen worker base."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from zipfile import ZipFile

import pytest


KIT = Path(__file__).resolve().parents[2] / "reproducibility"
BASE = KIT / "releases" / "4f21b4e6"
NAMES = ("private_feishu_service.py", "private_field_admission.py", "private_resident_witness.py")


def _pin(raw):
    return sha256(raw).hexdigest()


def _overlay(root):
    root.mkdir()
    sources = {}
    for name in NAMES:
        raw = f"Fixture overlay for {name}\n".encode()
        path = root / name
        path.write_bytes(raw)
        sources[name] = (path, _pin(raw))
    return sources


def test_rebuilds_the_same_v5_candidate_with_original_4f21_workers(tmp_path):
    from field_resident_release import seal_resident_release

    sources = _overlay(tmp_path / "overlay")
    receipt = seal_resident_release(tmp_path / "first", sources)
    again = seal_resident_release(tmp_path / "second", sources)
    assert receipt == again and receipt["files"] == 98
    base = json.loads((BASE / "source-lock.json").read_bytes())
    new = json.loads((tmp_path / "first/source-lock.json").read_bytes())
    assert receipt["base_release"] == base["release_tree_sha256"]
    assert set(new["files"]) - set(base["files"]) == {
        filename for filename, item in new["files"].items() if item["package_path"] in NAMES[1:]
    }
    untouched = {key: item for key, item in base["files"].items() if item["package_path"] not in NAMES}
    assert all(new["files"][key] == item for key, item in untouched.items())
    for folder in ("first", "second"):
        archive = tmp_path / folder / new["source_archive"]
        assert _pin(archive.read_bytes()) == receipt["source_archive_sha256"]
        with ZipFile(archive) as zipfile:
            assert len(zipfile.namelist()) == 98

    runpy.run_path(str(KIT / "rebuild.py"))["build"](
        SimpleNamespace(source=tmp_path / "second", release=receipt["release"], output=tmp_path / "rebuilt")
    )
    dest = tmp_path / "rebuilt" / receipt["release"]
    assert all((dest / name).read_bytes() == path.read_bytes() for name, (path, _) in sources.items())


@pytest.mark.parametrize("change", ["sha", "symlink", "extra", "output-exists"])
def test_refuses_unreviewed_source_or_destination(tmp_path, change):
    from field_resident_release import seal_resident_release

    sources = _overlay(tmp_path / "overlay")
    path, digest = sources[NAMES[0]]
    output = tmp_path / "release"
    if change == "sha":
        path.write_bytes(b"Changed after reviewing")
    if change == "symlink":
        alternate = path.with_name("alternate.py")
        path.rename(alternate)
        path.symlink_to(alternate)
    if change == "extra":
        sources["native_mission_worker.py"] = path, digest
    if change == "output-exists":
        output.mkdir()
        (output / "retained").write_bytes(b"original bytes")
    with pytest.raises((ValueError, FileExistsError)):
        seal_resident_release(output, sources)
    if change == "output-exists":
        assert (output / "retained").read_bytes() == b"original bytes"
    else:
        assert not output.exists()
