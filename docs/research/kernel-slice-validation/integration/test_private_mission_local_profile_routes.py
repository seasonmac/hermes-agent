"""Exercise sealed Route/worker subprocesses with temporary, offline profiles."""

from hashlib import sha256
import json
from pathlib import Path
import platform
from shlex import quote
import subprocess
import sys
from zipfile import ZipFile

import pytest

from private_mission_transport import NativeTurnFailed, Route
from private_stop_challenge import review_budget


HERE = Path(__file__).resolve().parent
ARCHIVES = HERE.parent / "reproducibility" / "releases"
PUBLIC = "native_mission_worker.py"
CLOSED = "native_generation_worker.py"
PACKET = {
    "mission": "local-preflight",
    "attempt": "same-attempt",
    "binding": "member",
    "payload": {},
}


def write(path, data):
    path.write_text(data)
    return path


def archived_worker(directory, release, entry):
    pack = ARCHIVES / release
    lock = json.loads((pack / "source-lock.json").read_bytes())
    archive = pack / lock["source_archive"]
    assert sha256(archive.read_bytes()).hexdigest() == lock["source_archive_sha256"]
    inventory = {spec["package_path"]: (name, spec["sha256"]) for name, spec in lock["files"].items()}
    directory.mkdir()
    with ZipFile(archive) as source:
        # The closed script imports a separately pinned sibling from the same directory.
        for name in {entry, PUBLIC}:
            member, expected = inventory[name]
            data = source.read(member)
            assert sha256(data).hexdigest() == expected
            (directory / name).write_bytes(data)
    return directory / entry


@pytest.fixture
def offline_repo(tmp_path):
    repo = tmp_path / "offline-checkout"
    repo.mkdir()
    (repo / "hermes_constants.py").symlink_to(HERE.parents[3] / "hermes_constants.py")
    write(repo / "run_agent.py", 'raise AssertionError("preflight cannot create a model agent")\n')
    cli = repo / "hermes_cli"
    cli.mkdir()
    (cli / "__init__.py").touch()
    write(cli / "env_loader.py", "def load_hermes_dotenv(**options): pass\n")
    write(cli / "config.py", """\
import json
from hermes_constants import get_hermes_home

def load_config():
    profile = get_hermes_home()
    return {"model": {"default": json.loads((profile / "config.yaml").read_text()), "provider": "offline"}}
""")
    write(cli / "runtime_provider.py", """\
import json
from pathlib import Path
from hermes_constants import get_hermes_home

def resolve_runtime_provider(*, target_model, **options):
    with Path("profile-observation.json").open("x") as evidence:
        json.dump({"home": str(get_hermes_home()), "model": target_model}, evidence)
    return {"api_mode": "offline", "api_key": "", "base_url": "", "provider": "offline"}
""")
    return repo


def profile_at(path, label):
    path.mkdir(mode=0o700)
    write(path / "config.yaml", json.dumps(label)).chmod(0o600)
    return path.resolve()


def launcher(path, profile):
    write(path, f"""\
#!/bin/sh
profile={quote(str(profile))}
case "$profile" in
    *'$'*|*[[:space:]]) exit 78 ;;
    /*) ;;
    *) exit 78 ;;
esac
canonical=$(cd -P "$profile" 2>/dev/null && pwd -P) || exit 78
[ "$canonical" = "$profile" ] && [ -O "$profile" ] && [ -O "$profile/config.yaml" ] &&
    [ -f "$profile/config.yaml" ] && [ ! -L "$profile/config.yaml" ] || exit 78
HERMES_HOME=$profile
export HERMES_HOME
exec {quote(sys.executable)} "$@"
""").chmod(0o700)
    return path


def route(python, worker, repo, state):
    return Route({
        "python": str(python),
        "worker": str(worker),
        "repo": str(repo),
        "state": str(state),
        "hostname": platform.node(),
        "sha256": sha256(worker.read_bytes()).hexdigest(),
    })


def turn(route, *, submit):
    with pytest.raises(NativeTurnFailed) as captured:
        route.receipt(PACKET, submit=submit)
    receipt = captured.value.receipt
    # Stop at the provider-config seam before constructing an agent or issuing any request.
    assert receipt["detail"] == "expected a configured TLS chat-completions provider"
    assert receipt["source_sha256"] == route.config["sha256"]
    assert receipt["hostname"] == platform.node()
    return receipt


@pytest.mark.parametrize(
    "release,entry,mode", [("c7ffb979", PUBLIC, "public_research"), ("ebc954fb", CLOSED, "closed")]
)
def test_two_local_launchers_keep_distinct_profiles_and_state(
    tmp_path, monkeypatch, offline_repo, release, entry, mode
):
    worker = archived_worker(tmp_path / "workers", release, entry)
    inherited = profile_at(tmp_path / "inherited", "inherited-model")
    first_home = profile_at(tmp_path / "first profile", "first-model")
    peer_home = profile_at(tmp_path / "peer profile", "peer-model")
    monkeypatch.setenv("HERMES_HOME", str(inherited))
    first = route(launcher(tmp_path / "first-launch", first_home), worker, offline_repo, tmp_path / "first-state")
    peer = route(launcher(tmp_path / "peer-launch", peer_home), worker, offline_repo, tmp_path / "peer-state")
    plain = route(sys.executable, worker, offline_repo, tmp_path / "legacy-state")

    for selected, home, model in (
        (first, first_home, "first-model"),
        (peer, peer_home, "peer-model"),
        (plain, inherited, "inherited-model"),
    ):
        original = turn(selected, submit=True)
        assert original["mode"] == mode
        assert original["receipt_replay"] is False
        assert not original.get("native_id") and not original.get("provider_requests")
        (observed,) = Path(selected.config["state"]).glob("*/profile/profile-observation.json")
        assert json.loads(observed.read_bytes()) == {"home": str(home), "model": model}
        assert turn(selected, submit=False) == {**original, "receipt_replay": True}
        with pytest.raises(NativeTurnFailed) as replay:
            selected.query_terminal(PACKET, mode=mode)
        assert replay.value.receipt == {**original, "receipt_replay": True}
        assert sorted(p.name for p in home.iterdir()) == ["config.yaml"]


def test_malformed_launcher_does_not_fall_back_to_inherited_profile(tmp_path, monkeypatch, offline_repo):
    worker = archived_worker(tmp_path / "workers", "c7ffb979", PUBLIC)
    inherited = profile_at(tmp_path / "inherited", "inherited-model")
    alias = tmp_path / "alias"
    alias.symlink_to(inherited, target_is_directory=True)
    monkeypatch.setenv("HERMES_HOME", str(inherited))
    monkeypatch.setenv("HOME", str(tmp_path))
    state = tmp_path / "attempt-state"
    for wrong in ("", "inherited", tmp_path / "missing", alias):
        selected = route(launcher(tmp_path / "invalid-launch", wrong), worker, offline_repo, state)
        for submit in (True, False):
            with pytest.raises(subprocess.CalledProcessError) as captured:
                selected.receipt(PACKET, submit=submit)
            assert captured.value.returncode == 78
        assert not state.exists()


def test_automatic_stop_review_still_requires_distinct_hosts():
    config = {
        "independent_stop_review_v1": {"slots": 5},
        "public_request_channels": [{"url": "https://example.invalid/"}],
        "planner_research": True,
        "parent_source_handoff": True,
        "private_research_v2": True,
        "independent_browser_qa": True,
        "lead": "mac",
        "closed_nodes": {"mac": {}, "ubuntu": {}},
        "nodes": {"mac": {"hostname": "peer-a"}, "ubuntu": {"hostname": "peer-b"}},
    }
    assert review_budget(config) == 5
    config["nodes"]["ubuntu"]["hostname"] = "peer-a"
    with pytest.raises(ValueError, match="independent node routes"):
        review_budget(config)
