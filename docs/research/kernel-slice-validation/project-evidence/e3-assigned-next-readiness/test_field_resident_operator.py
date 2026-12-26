"""Exercise the explicit resident operator with the original controller store."""

from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def resident(tmp_path, monkeypatch, request):
    integration = Path(__file__).resolve().parents[2] / "integration"
    runtime = Path(__file__).resolve().parents[6] / "collaboration-runtime" / "src"
    monkeypatch.syspath_prepend(str(integration))
    monkeypatch.syspath_prepend(str(runtime))
    from field_admission import _canonical, _sha
    from prepare_activation import RELEASE as HISTORICAL_RELEASE
    from private_field_admission import OriginalSenderAck, roster_sha256
    from private_feishu_service import PrivateBridge
    from test_private_feishu_service import event, setup
    import field_resident_operator as entry

    config, policy = setup(tmp_path)
    scratch = tmp_path / "prepared"
    scratch.mkdir(mode=0o700)
    (scratch / "sealed-indexes").mkdir(mode=0o700)
    goal = "【测试】Follow the sealed scope."
    release = _sha(b"prospective resident candidate")
    declared = HISTORICAL_RELEASE if getattr(request, "param", None) == "historical" else release
    goal_pin = _sha(goal.encode())
    approvals, windows, membership = {}, [], {}
    private_windows = {}
    for label in ("A", "B"):
        folder = scratch / label
        folder.mkdir(mode=0o700)
        scope = _sha(label.encode())
        approval = tmp_path / f"GO-{label}"
        approval.write_bytes((scope + "\n").encode())
        approval.chmod(0o400)
        approvals[label] = (approval, _sha(approval.read_bytes()))
        mission = f"field-resident-{label}"
        raw = _canonical(dict(lead="mac", group_demand_alignment_v1=True, test_window=label))
        (folder / "template.json").write_bytes(raw)
        (folder / "template.json").chmod(0o400)
        (folder / "peer-mission").write_text(mission)
        window = dict(mission=mission, template_sha256=_sha(raw), approval_scope_sha256=scope)
        private_windows[label] = dict(window, goal_sha256=goal_pin)
        windows.append(dict(window, id=label, require_terminal_window=None if label == "A" else "A"))
        for suffix in (".json", "-source-receipt.json"):
            (scratch / "sealed-indexes" / (label + suffix)).write_bytes(b"{}")
        membership[label] = dict(body_sha256=_sha(b"{}"), http_response_receipt_sha256=_sha(b"{}"))

    (scratch / "membership.json").write_bytes(_canonical({"windows": membership}))
    (scratch / "sampling.json").write_bytes(b"{}")
    protocol = dict(goal=goal, release=declared, sampling_sha256=_sha(b"{}"),
                    membership_sha256=_sha((scratch / "membership.json").read_bytes()))
    (scratch / "protocol.json").write_bytes(_canonical(protocol))
    models = {node: {"provider": "synthetic", "model": node} for node in ("mac", "ubuntu")}
    workers = {node: [_sha(node.encode())] for node in models}
    plan = dict(release=declared, protocol_sha256=_sha(_canonical(protocol)), windows=windows,
                goal_sha256=goal_pin, default_template_sha256=_sha(Path(policy["template"]).read_bytes()),
                controller_roster_sha256=_sha(_canonical(config)), workers=workers, models=models)
    (scratch / "plan.json").write_bytes(_canonical(plan))
    plan_sha256 = _sha(_canonical(plan))
    sender = {"deployment_sha256": _sha(b"independent sender"), "node": "ubuntu", "service": "hermes-gateway.service"}
    pins = dict(field_plan_sha256=plan_sha256, roster_sha256=roster_sha256(config),
                sender_deployment_sha256=sender["deployment_sha256"])
    policy["field_admission_v1"] = dict(pins, budget=1000000, reserve=10000, windows=private_windows)
    bridge = PrivateBridge(config, policy)
    db = Path(config["database"])
    db.chmod(0o600)
    instance = entry.ResidentController(
        release=release, package=str(integration), database=str(db),
        owner_instance_sha256=_sha(b"authenticated resident instance"),
        service_sha256=_sha((integration / "private_feishu_service.py").read_bytes()),
        admission_sha256=_sha((integration / "private_field_admission.py").read_bytes()),
        policy_sha256=_sha(_canonical(policy)), database_device=db.stat().st_dev, database_inode=db.stat().st_ino,
    )
    observation = dict(controller_authenticated=True, release=release, resident_controller=asdict(instance),
                       default_template_sha256=plan["default_template_sha256"],
                       controller_roster_sha256=plan["controller_roster_sha256"],
                       windows={"A": {"queued": False}, "B": {"queued": False}},
                       unacknowledged_projections=0, inflight_controller_jobs=0, unconsumed_current_human_grants=0,
                       **{node: dict(models[node], workers=workers[node], feishu="connected") for node in models})
    sent, reads, observations = [], [], []

    def post(projection, *, sender):
        assert sender == {"deployment_sha256": pins["sender_deployment_sha256"],
                          "node": "ubuntu", "service": "hermes-gateway.service"}
        assert not sent
        native = "om_A123"
        packet = event(projection["text"], sender_type="app", sender_id="cli-ubuntu", message_id=native)
        assert bridge.inbound("mac", packet) == {"action": "retry"}
        assert bridge.project("ubuntu", dict(projection_id=projection["uuid"], chat_id="oc-ubuntu", message_id=native)) == {"action": "recorded"}
        sent.append(OriginalSenderAck(projection, native, 1, **pins))
        return {"projection_id": projection["uuid"], "native_message": native, "recorded": 1}

    def read_ack(**scope):
        reads.append(scope)
        (receipt,) = sent
        assert scope == {key: value for key, value in asdict(receipt).items() if key != "recorded"}
        return receipt

    def observe():
        observations.append(True)
        return observation

    shared = dict(bridge=bridge, resident=instance, original_go=approvals["A"],
                  read_runtime=observe, read_original_ack=read_ack)

    def start(**kwargs):
        return entry.start_resident_window(scratch, plan_sha256, "A", **(shared | dict(sender=sender, project_prepared=post) | kwargs))

    def resume(**kwargs):
        return entry.resume_resident_window(scratch, plan_sha256, "A", **(shared | kwargs))

    def transition(**changes):
        receipt = {"schema": "hermes-e3-resident-transition-v1", "authorized": True,
                   "original_plan_sha256": plan_sha256, "original_release": declared,
                   "resident_controller": asdict(instance), "sender_deployment_sha256": pins["sender_deployment_sha256"],
                   "approval_scope_sha256": {window["id"]: window["approval_scope_sha256"] for window in windows}}
        raw = _canonical(receipt | changes)
        path = tmp_path / f"transition-{_sha(raw)}.json"
        path.write_bytes(raw)
        path.chmod(0o400)
        return path, _sha(raw)

    return SimpleNamespace(start=start, resume=resume, post=post, reads=reads, sent=sent, bridge=bridge,
                           observation=observation, config=config, policy=policy, scratch=scratch,
                           approval=approvals["A"][0], instance=instance, PrivateBridge=PrivateBridge,
                           observations=observations, transition=transition)


def test_one_normal_send_matches_the_independent_original_ack(resident):
    proof = resident.start()
    assert proof["trigger_message_id"] == "om_A123" and proof["pre_dispatch"] is True
    assert len(resident.sent) == len(resident.reads) == 1
    assert not (resident.bridge.root / "field-resident-A").exists()


def test_open_original_once_and_resume_is_readback_only(resident):
    def ambiguous(*args, **kwargs):
        resident.post(*args, **kwargs)
        raise TimeoutError("lost original response")

    with pytest.raises(TimeoutError, match="lost original response"):
        resident.start(project_prepared=ambiguous)
    assert (resident.scratch / "A" / "launch-started").exists()
    with pytest.raises(ValueError, match="already attempted"):
        resident.start()
    assert not resident.reads

    proof = resident.resume()
    assert proof["trigger_message_id"] == "om_A123" and proof["pre_dispatch"] is True
    assert resident.resume() == proof
    assert len(resident.sent) == 1 and len(resident.reads) == 2
    assert not (resident.bridge.root / "field-resident-A").exists()


def test_marker_only_has_no_native_recovery_and_makes_no_read(resident):
    from collab_runtime.store import Rejected

    scope = resident.approval.read_bytes()
    for path in (resident.scratch / "A" / "launch-started",
                 resident.approval.parent / (scope.decode().strip() + ".launch-started")):
        path.write_bytes(scope)
        path.chmod(0o400)
    with pytest.raises((ValueError, Rejected), match="no exact persisted arm"):
        resident.resume()
    assert not resident.sent and not resident.reads and not resident.observations


@pytest.mark.parametrize("mismatch", ["other-db", "changed-inode", "public-db", "owner-process", "sender"])
def test_exact_active_store_before_go_or_io(resident, tmp_path, mismatch):
    if mismatch == "other-db":
        database = tmp_path / "another.sqlite"
        bridge = resident.PrivateBridge(dict(resident.config, database=str(database)), resident.policy)
        database.chmod(0o600)
        overrides = {"bridge": bridge}
    elif mismatch == "changed-inode":
        overrides = {"resident": replace(resident.instance, database_inode=resident.instance.database_inode + 1)}
    elif mismatch == "public-db":
        Path(resident.instance.database).chmod(0o644)
        overrides = {}
    elif mismatch == "sender":
        overrides = {"sender": {"deployment_sha256": "a" * 64, "node": "ubuntu", "service": "hermes-gateway.service"}}
    else:
        resident.observation["resident_controller"]["owner_instance_sha256"] = "a" * 64
        overrides = {}
    with pytest.raises(ValueError):
        resident.start(**overrides)
    assert not resident.sent and not resident.reads
    assert not (resident.scratch / "A" / "launch-started").exists()


@pytest.mark.parametrize("resident", ["historical"], indirect=True)
def test_separate_approved_transition_preserves_original_plan_and_go_bytes(resident):
    immutable = [resident.approval, resident.scratch / "plan.json", resident.scratch / "protocol.json"]
    before = [path.read_bytes() for path in immutable]
    with pytest.raises(ValueError):
        resident.start()
    with pytest.raises(ValueError):
        resident.start(resident_transition=resident.transition(sender_deployment_sha256="a" * 64))
    assert not resident.sent and not resident.reads and not resident.observations
    assert not (resident.scratch / "A" / "launch-started").exists()

    approved = resident.transition()
    proof = resident.start(resident_transition=approved)
    assert proof["pre_dispatch"] is True and len(resident.sent) == 1
    with pytest.raises(ValueError):
        resident.resume()
    assert resident.resume(resident_transition=approved) == proof
    assert [path.read_bytes() for path in immutable] == before
    assert len(resident.sent) == 1
