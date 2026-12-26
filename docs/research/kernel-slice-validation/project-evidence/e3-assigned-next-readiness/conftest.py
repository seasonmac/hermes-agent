"""Use the frozen Ubuntu sender in tests for the original field deployment."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture(scope="session")
def sealed_ubuntu_sender():
    release = Path(__file__).resolve().parents[2] / "reproducibility/ubuntu-sender/48eefdec"
    lock = json.loads((release / "source-lock.json").read_bytes())
    raw = (release / lock["source_archive"]).read_bytes()
    assert sha256(raw).hexdigest() == lock["source_archive_sha256"]
    with ZipFile(BytesIO(raw)) as archive:
        files = {name: archive.read(f"mission_feishu_gateway/{name}") for name in ("__init__.py", "plugin.yaml")}
    members = {name: {"bytes": len(data), "sha256": sha256(data).hexdigest()} for name, data in files.items()}
    assert members == lock["members"]
    return files
