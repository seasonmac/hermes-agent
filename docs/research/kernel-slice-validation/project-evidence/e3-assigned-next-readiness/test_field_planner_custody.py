"""Read both retained planning artifacts through the actual local route."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat
import sys
from types import SimpleNamespace

import pytest


def _sha(raw):
    return sha256(raw).hexdigest()


def _digest(body):
    return _sha(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())


def _write(path, body):
    path.write_text(json.dumps(body, separators=(",", ":"), sort_keys=True))
    return path, _sha(path.read_bytes())


def _custody(tmp_path, monkeypatch, *, remote=False):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "integration"))
    monkeypatch.syspath_prepend(str(project.parents[3] / "collaboration-runtime/src"))
    from private_mission_transport import Route, identity, submission_receipt_digest

    root = tmp_path.resolve()
    state, runtime, output = (root / name for name in ("worker", "runtime", "custody"))
    for path in (state, runtime, output):
        path.mkdir(mode=0o700)
    mission, attempt, node = "fixture-A", "planner-original", "mac"
    index = "https://api.github.com/search/issues?per_page=6"
    repo = root / "package"
    repo.mkdir()
    route = Route({"state": str(state), "python": sys.executable, "repo": str(repo),
                   "hostname": "local-fixture", "sha256": _sha(b"original worker")})
    if remote:
        route.config["ssh"] = "frozen-remote-fixture"
    contract = dict(mission=mission, lead=node, nodes={node: route.config}, planner_research=True,
                    public_request_channels=[{"url": index}])
    packet = dict(mission=mission, attempt=attempt, binding="authorized-plan",
                  payload={"public_request_channels": contract["public_request_channels"]})
    folder = state / _digest([mission, attempt])
    folder.mkdir(mode=0o700)
    for name in ("captures", "excerpts"):
        (folder / name).mkdir(mode=0o700)
    body, text = b'{"items":[]}', b'{"rows":[],"columns":["html_url"]}'
    body_path = folder / "captures" / _sha(body)
    view_path = folder / "excerpts" / _sha(text)
    for path, data in ((body_path, body), (view_path, text)):
        path.write_bytes(data)
        path.chmod(0o600)
    cap = dict(requested_url=index, url=index, status=200, truncated=False, sha256=_sha(body), bytes=len(body),
               presentation="github_frozen_issue_index_v1", path=str(body_path), mime="application/json",
               rendered_excerpt={"sha256": _sha(text), "bytes": len(text), "path": str(view_path)})
    receipt = dict(identity(packet), mode="public_research", status="completed", native_id="hermes-terminal",
                   hostname=route.config["hostname"], source_sha256=route.config["sha256"], final_response="{}",
                   turns=[{"turn_id": "hermes-terminal", "response": "{}"}], captures=[cap],
                   fingerprint=_digest([packet, "public_research"]))
    archive = root / "archive"
    original = archive / mission
    (original / "receipts").mkdir(parents=True)
    receipt_ref = _write(original / "receipts" / (_digest(attempt) + ".json"), receipt)
    _write(original / "contract.json", contract)
    with closing(sqlite3.connect(original / "mission.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE attempts(mission,id,binding,step,payload,payload_hash,native_id,state);
            CREATE TABLE bindings(id,node,agent,native_target);
        """)
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)",
                   (mission, attempt, packet["binding"], "plan", json.dumps(packet["payload"]),
                    receipt["payload_hash"], receipt["native_id"], "completed"))
        db.execute("INSERT INTO bindings VALUES (?,?,?,?)", (packet["binding"], node, node, receipt["session_id"]))
    facts = dict(mission=mission)
    views = [{key: cap[key] for key in ("requested_url", "url", "status", "sha256", "bytes", "truncated")}]
    record = dict(mission=mission, proposals=[], ledger_facts=facts, planning_observations=dict(
        mission=mission, plan_attempt=attempt, native_turn=receipt["native_id"], captures=views,
        receipt_sha256=submission_receipt_digest(receipt),
    ))
    _write(original / "group-round-result.json", record)
    inventory = _write(root / "inventory.json", {
        file.relative_to(archive).as_posix(): _sha(file.read_bytes())
        for file in original.rglob("*") if file.is_file()
    })
    cold = _write(root / "cold.json", dict(
        mission=mission, contract_sha256=_digest(contract), authenticated_seed_count=1,
        final_group_reply_count=1, private_plan_admissions=1, operator_redrives=[],
        group_rounds={"results": [{"mission": mission, "sha256": _digest(record)}]},
        audited_round_summaries=[{"mission": mission, "ledger_facts_sha256": _digest(facts)}],
        cold_replay=dict(same_sql_dump=True, new_group_sends=0, new_private_dispatches=0,
                         new_native_or_provider_requests=0),
    ))
    return SimpleNamespace(
        args=dict(cold=cold, archive_root=archive, inventory=inventory, round_mission=mission,
                  route=route, output=output, runtime_root=runtime),
        receipt=receipt_ref[0], body=body_path, view=view_path,
    )


@pytest.fixture
def custody(tmp_path, monkeypatch):
    return _custody(tmp_path, monkeypatch)


def test_seals_exact_original_pair_and_retries_in_place(custody):
    from field_planner_custody import collect_planner_sources

    source_files = [custody.body, custody.view, custody.receipt]
    before = {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mode) for p in source_files}
    first = collect_planner_sources(**custody.args)
    sealed = [first["native_indexes"] / custody.body.name, first["planner_excerpts"] / custody.view.name]
    old_inodes = [path.stat().st_ino for path in sealed]
    assert [path.read_bytes() for path in sealed] == [before[custody.body][0], before[custody.view][0]]
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o400 for path in sealed)
    assert collect_planner_sources(**custody.args) == first
    assert [path.stat().st_ino for path in sealed] == old_inodes
    assert {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mode) for p in source_files} == before


@pytest.mark.parametrize("damage, error", [
    ("receipt", "differs from its seal"), ("worker", "original local route"),
    ("body", "HTTP body differs"), ("view", "excerpt file is unavailable"), ("runtime", "outside the original"),
    ("rebind", "existing planner artifact differs"), ("annex-link", "owner-private rendered excerpt annex"),
])
def test_refuses_uncertain_custody(custody, monkeypatch, damage, error):
    from field_planner_custody import collect_planner_sources

    args = dict(custody.args)
    route, output = args["route"], args["output"]
    if damage in {"receipt", "body", "view"}:
        path = getattr(custody, damage)
        path.write_bytes(b"x" + path.read_bytes()[1:])
    elif damage == "worker":
        args["route"] = type(route)(dict(route.config, hostname="other"))
    elif damage == "runtime":
        args["output"] = args["runtime_root"]
    elif damage == "annex-link":
        (output / "native-indexes").symlink_to(custody.body.parent, target_is_directory=True)
    else:
        (output / "native-indexes").mkdir(mode=0o700)
        copied = output / "native-indexes" / custody.body.name
        copied.write_bytes(b"conflicting prior artifact")
        copied.chmod(0o400)
    if damage in {"receipt", "worker", "runtime"}:
        monkeypatch.setattr(type(route), "capture", lambda *_: pytest.fail("examined an unauthorized source"))
    with pytest.raises(ValueError, match=error):
        collect_planner_sources(**args)
    assert not (output / "planner-excerpts").exists()


def test_refuses_even_the_frozen_route_when_it_requires_ssh(tmp_path, monkeypatch):
    from field_planner_custody import collect_planner_sources

    custody = _custody(tmp_path, monkeypatch, remote=True)
    route = custody.args["route"]
    monkeypatch.setattr(type(route), "invoke", lambda *_: pytest.fail("attempted a remote read"))
    with pytest.raises(ValueError, match="original local route"):
        collect_planner_sources(**custody.args)
    assert not list(custody.args["output"].iterdir())
