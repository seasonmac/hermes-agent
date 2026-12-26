"""Moved receipts remain verifiable without the original machine's working paths."""

from hashlib import sha256
import json

import pytest


def test_broken_absolute_paths_recover_only_by_content_and_detect_changed_screenshot(
    tmp_path,
):
    import importlib.util

    assert importlib.util.find_spec("private_correction_archive"), (
        "no portable evidence reader"
    )
    from private_correction_archive import portable_proof

    folder = tmp_path / "artifacts" / "test"
    folder.mkdir(parents=True)
    pixels = b"private screenshot bytes"
    shot = sha256(pixels).hexdigest()
    shotfile = folder / (shot + ".png")
    shotfile.write_bytes(pixels)
    raw = json.dumps(
        {
            "screenshots": [
                {
                    "label": "before",
                    "path": "/gone/run/before.png",
                    "sha256": shot,
                    "bytes": len(pixels),
                }
            ]
        }
    ).encode()
    checksum = sha256(raw).hexdigest()
    (folder / (checksum + ".json")).write_bytes(raw)
    indexed = {}
    portable_proof(tmp_path, checksum, indexed)
    assert indexed[checksum] == "artifacts/test/" + checksum + ".json"
    assert indexed[shot] == "artifacts/test/" + shot + ".png"
    shotfile.write_bytes(b"changed")
    with pytest.raises(ValueError, match="screenshot"):
        portable_proof(tmp_path, checksum, {})
