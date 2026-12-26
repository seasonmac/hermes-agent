"""Use the original PrivateBridge projection/ACK path on an isolated ledger."""

from contextlib import contextmanager
from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

import field_admission
from test_field_admission import _fixture


SENDER_PLUGIN = "48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980"


def fixture(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "integration"))
    from test_private_feishu_service import event, setup

    args, _, runtime = _fixture(tmp_path)
    result = field_admission.prepare_field(**args)
    scratch = args["scratch"]
    config, policy = setup(tmp_path)
    default = args["handoff"] / "prospective-default-template.json"
    default.chmod(0o400)
    policy["template"] = str(default)
    config_path, policy_path = tmp_path / "roster.json", tmp_path / "private-policy.json"
    for path, value in ((config_path, config), (policy_path, policy)):
        path.write_bytes(field_admission._canonical(value))
        path.chmod(0o400)
    plan_path = scratch / "plan.json"
    plan, protocol = field_admission.load_prepared(scratch, result["plan_sha256"])
    plan["controller_roster_sha256"] = field_admission._sha(config_path.read_bytes())
    template_path = scratch / "A" / "template.json"
    template = dict(json.loads(template_path.read_bytes()), group_demand_alignment_v1=True)
    template_path.chmod(0o600)
    template_path.write_bytes(field_admission._canonical(template))
    template_path.chmod(0o400)
    window = plan["windows"][0]
    window["template_sha256"] = field_admission._sha(template_path.read_bytes())
    plan_path.chmod(0o600)
    plan_path.write_bytes(field_admission._canonical(plan))
    plan_path.chmod(0o400)
    plan_pin = field_admission._sha(plan_path.read_bytes())
    policy_pin = field_admission._sha(policy_path.read_bytes())
    activation = tmp_path / "activation-plan.json"
    activation.write_bytes(field_admission._canonical({
        "schema": "hermes-e3-4f21-activation-preparation-v1",
        "activation_ready": False,
        "candidate_release": plan["release"],
        "baseline": {"controller_config_path": str(config_path),
                     "controller_config_sha256": plan["controller_roster_sha256"]},
        "destinations": {"policy": str(policy_path), "template": str(default)},
        "artifacts": {"prospective-policy.json": policy_pin, "prospective-template.json": plan["default_template_sha256"]},
    }))
    activation.chmod(0o400)
    activation_pin = field_admission._sha(activation.read_bytes())
    runtime.update(controller_roster_sha256=plan["controller_roster_sha256"],
                   active_policy_path=str(policy_path), active_policy_sha256=policy_pin)
    journal_directory = tmp_path / "ubuntu-profile" / "plugins" / "mission-feishu-gateway"
    plugin = {"plugin_sha256": SENDER_PLUGIN, "plugin_path": str(journal_directory / "__init__.py"),
              "journal_directory": str(journal_directory)}
    prior_process = {"pid": 101, "invocation_sha256": "1" * 64}
    active_process = {"pid": 202, "invocation_sha256": "2" * 64}
    sender_deployment = tmp_path / "sender-deployment.json"
    sender_raw = field_admission._canonical({
        "schema": "hermes-e3-ubuntu-sender-deployment-v1", "authorized": True, "node": "ubuntu",
        "field_plan_sha256": plan_pin, "activation_plan_sha256": activation_pin,
        "service": "hermes-gateway.service", "journal_directory": str(journal_directory),
        "plugin_sha256": SENDER_PLUGIN, "previous_process": prior_process, "active_process": active_process,
    })
    sender_deployment.write_bytes(sender_raw)
    sender_deployment.chmod(0o400)
    sender_pin = field_admission._sha(sender_raw)
    runtime["ubuntu_sender"] = {"authenticated": True, "node": "ubuntu", "service": "hermes-gateway.service",
                                "active_writers": [dict(plugin, process=active_process)],
                                "retired_process": prior_process, "cli": dict(plugin),
                                "feishu": {"state": "connected", "writer_pid": active_process["pid"],
                                           "heartbeat_current": True}}

    def read_runtime():
        if "ubuntu_sender" in runtime:
            runtime["ubuntu_sender"]["checked_at_utc"] = datetime.now(UTC).isoformat()
        return runtime

    original_go = (tmp_path / "existing-external-authority", "0" * 64)
    moment = []
    attached = []

    @contextmanager
    def admission_route(route):
        moment.append("installed")
        attached.append(route)
        try:
            yield
        finally:
            moment.append("restored")

    def peer(prepared, *, sender):
        moment.append("peer")
        assert sender == {"node": "ubuntu", "service": "hermes-gateway.service", "cli": plugin,
                          "deployment_sha256": sender_pin,
                          "previous_process": prior_process, "active_process": active_process}
        route = attached[0]
        packet = event(prepared["text"], sender_type="app", sender_id="cli-ubuntu", message_id="om_peer")
        assert route.inbound("mac", dict(packet, sender_id="another-app"))["action"] == "ignore"
        assert route.inbound("mac", packet)["action"] == "retry"
        assert route.project("ubuntu", dict(projection_id=prepared["uuid"], chat_id="oc-ubuntu",
                                           message_id=packet["message_id"])) == {"action": "recorded"}
        assert route.inbound("mac", packet)["action"] == "private_queued"
        return dict(projection_id=prepared["uuid"], native_message=packet["message_id"], recorded=1)

    def authorized(*arguments, original_go, read_runtime, native_start):
        # Exercise transport after the existing authority gate without making a GO.
        assert arguments == (scratch, plan_pin, "A")
        assert original_go == (tmp_path / "existing-external-authority", "0" * 64)
        assert read_runtime()["controller_authenticated"] is True
        return native_start(dict(window, template_path=template_path, goal=protocol["goal"]))

    return dict(scratch=scratch, plan_sha256=plan_pin, label="A", original_go=original_go,
                activation_plan=(activation, activation_pin), sender_deployment=(sender_deployment, sender_pin),
                read_runtime=read_runtime, admission_route=admission_route, project_prepared=peer
                ), moment, authorized, config, policy


def test_one_native_projection_verified_through_original_bridge(tmp_path, monkeypatch):
    import field_native_start as native

    args, moment, authorized, _, policy = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(native, "admit_window", authorized)
    proof = native.start_original_window(**args)
    assert proof["mission"] == "test-frozen-A" and proof["trigger_message_id"] == "om_peer"
    assert proof["sender_deployment_sha256"] == args["sender_deployment"][1]
    assert proof["pre_dispatch"] is True and proof["prior_entries"] == proof["prior_rounds"] == 0
    assert moment == ["installed", "peer", "restored"]
    run = args["scratch"] / "A"
    assert json.loads((run / "admission.json").read_bytes()) == proof
    assert not (Path(policy["state_root"]) / proof["mission"]).exists()
    restored = json.loads((run / "restored.json").read_bytes())
    assert restored["original_plist"] and restored["original_template"] and restored["prior_private_contracts"] == 0


def test_missing_existing_authority_never_opens_route_or_controller(tmp_path, monkeypatch):
    import field_native_start as native

    args, moment, _, config, _ = fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        native.start_original_window(**args)
    assert not moment and not Path(config["database"]).exists()


@pytest.mark.parametrize("change", ["active-policy", "activation-plan", "route-install"])
def test_repointed_policy_cannot_admit_into_another_private_state_root(tmp_path, monkeypatch, change):
    import field_native_start as native

    args, moment, authorized, config, policy = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(native, "admit_window", authorized)
    wrong_root = tmp_path / "different-state-root"
    activation = args["activation_plan"][0]
    plan = json.loads(activation.read_bytes())
    policy_path = Path(plan["destinations"]["policy"])
    raw = field_admission._canonical(dict(policy, state_root=str(wrong_root)))

    def overwrite(path, content):
        path.chmod(0o600)
        path.write_bytes(content)
        path.chmod(0o400)

    if change == "activation-plan":
        plan["artifacts"]["prospective-policy.json"] = field_admission._sha(raw)
        overwrite(activation, field_admission._canonical(plan))
    if change == "route-install":
        installed = args["admission_route"]

        @contextmanager
        def change_on_route_install(bridge):
            with installed(bridge):
                overwrite(policy_path, raw)
                yield

        args["admission_route"] = change_on_route_install
    else:
        overwrite(policy_path, raw)
    with pytest.raises(ValueError):
        native.start_original_window(**args)
    assert moment == (["installed", "restored"] if change == "route-install" else [])
    assert not wrong_root.exists()
    if change != "route-install":
        assert not Path(config["database"]).exists()


@pytest.mark.parametrize("key", ["active_policy_path", "active_policy_sha256"])
def test_authenticated_runtime_policy_must_match_the_sealed_activation(tmp_path, monkeypatch, key):
    import field_native_start as native

    args, moment, authorized, config, _ = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(native, "admit_window", authorized)
    args["read_runtime"]()[key] = "unexpected-policy"
    with pytest.raises(ValueError, match="fresh authenticated runtime policy"):
        native.start_original_window(**args)
    assert not moment and not Path(config["database"]).exists()


def _isolated_authority(args, tmp_path):
    plan, _ = field_admission.load_prepared(args["scratch"], args["plan_sha256"])
    window, = (item for item in plan["windows"] if item["id"] == args["label"])
    scope = window["approval_scope_sha256"]
    private = tmp_path / "isolated-authority"
    private.mkdir(mode=0o700)
    approval = private / "fixture-approval"
    raw = (scope + "\n").encode()
    approval.write_bytes(raw)
    approval.chmod(0o400)
    args["original_go"] = approval, field_admission._sha(raw)
    return private / (scope + ".launch-started")


@pytest.mark.parametrize("failure", ["missing", "stale", "old-digest", "mixed", "prior-pid", "journal",
                                    "heartbeat", "feishu-pid", "disconnected", "retired"])
def test_unqualified_ubuntu_sender_never_consumes_original_or_opens_route(tmp_path, monkeypatch, failure):
    import field_native_start as native

    args, moment, _, config, _ = fixture(tmp_path, monkeypatch)
    durable_marker = _isolated_authority(args, tmp_path)
    real_read_runtime = args["read_runtime"]
    runtime = real_read_runtime()
    sender = runtime["ubuntu_sender"]
    writer = sender["active_writers"][0]
    if failure == "missing":
        del runtime["ubuntu_sender"]
    elif failure == "stale":
        def stale_runtime():
            current = real_read_runtime()
            current["ubuntu_sender"]["checked_at_utc"] = "2020-01-01T00:00:00+00:00"
            return current
        args["read_runtime"] = stale_runtime
    elif failure == "old-digest":
        writer["plugin_sha256"] = "af7a9224dbf694e575f454a787aab75b6d1155dae46a159694d1be5b2d3a8c33"
    elif failure == "mixed":
        sender["active_writers"].append(dict(writer, process=sender["retired_process"]))
    elif failure == "prior-pid":
        writer["process"] = dict(writer["process"], pid=sender["retired_process"]["pid"])
    elif failure == "journal":
        sender["cli"]["journal_directory"] = str(tmp_path / "another-journal")
    elif failure == "heartbeat":
        sender["feishu"]["heartbeat_current"] = False
    elif failure == "feishu-pid":
        sender["feishu"]["writer_pid"] = sender["retired_process"]["pid"]
    elif failure == "disconnected":
        sender["feishu"]["state"] = "disconnected"
    else:
        sender["retired_process"] = None

    with pytest.raises(ValueError, match="Ubuntu sender"):
        native.start_original_window(**args)
    assert not moment and not Path(config["database"]).exists()
    assert not durable_marker.exists() and not (args["scratch"] / "A" / "launch-started").exists()


@pytest.mark.parametrize("failure", ["missing", "unapproved", "wrong-plan", "same-pid", "writable-by-group"])
def test_sender_deployment_requires_independently_retained_authority(tmp_path, monkeypatch, failure):
    import field_native_start as native

    args, moment, _, config, _ = fixture(tmp_path, monkeypatch)
    durable_marker = _isolated_authority(args, tmp_path)
    path, original_pin = args["sender_deployment"]
    if failure == "missing":
        args["sender_deployment"] = None
    elif failure == "writable-by-group":
        path.chmod(0o440)
    else:
        deployment = json.loads(path.read_bytes())
        if failure == "unapproved":
            deployment["authorized"] = False
        elif failure == "wrong-plan":
            deployment["field_plan_sha256"] = "0" * 64
        else:
            deployment["active_process"]["pid"] = deployment["previous_process"]["pid"]
        raw = field_admission._canonical(deployment)
        path.chmod(0o600)
        path.write_bytes(raw)
        path.chmod(0o400)
        assert field_admission._sha(raw) != original_pin
        args["sender_deployment"] = path, field_admission._sha(raw)
    args["read_runtime"] = lambda: pytest.fail("ineligible sender reached runtime")
    with pytest.raises(ValueError, match="Ubuntu sender deployment"):
        native.start_original_window(**args)
    assert not moment and not Path(config["database"]).exists()
    assert not durable_marker.exists() and not (args["scratch"] / "A" / "launch-started").exists()


def test_bound_ubuntu_sender_is_checked_before_the_real_one_attempt_gate(tmp_path, monkeypatch):
    import field_native_start as native

    args, moment, _, _, _ = fixture(tmp_path, monkeypatch)
    durable_marker = _isolated_authority(args, tmp_path)
    read, invoke = args["read_runtime"], args["project_prepared"]

    def runtime():
        assert not durable_marker.exists()
        return read()

    def send(packet, *, sender):
        assert durable_marker.is_file()
        return invoke(packet, sender=sender)

    args.update(read_runtime=runtime, project_prepared=send)
    proof = native.start_original_window(**args)
    assert proof["sender_deployment_sha256"] == args["sender_deployment"][1]
    assert moment == ["installed", "peer", "restored"]
    assert (args["scratch"] / "A" / "launch-started").read_bytes() == durable_marker.read_bytes()


@pytest.mark.parametrize("existing", ["contract", "state", "racing-contract"])
def test_previous_or_racing_native_start_cannot_send(tmp_path, monkeypatch, existing):
    import field_native_start as native
    from collab_runtime.store import Rejected

    args, moment, authorized, config, policy = fixture(tmp_path, monkeypatch)
    from private_feishu_service import PrivateBridge

    monkeypatch.setattr(native, "admit_window", authorized)
    mission = (args["scratch"] / "A" / "peer-mission").read_text()
    default = PrivateBridge(config, policy)

    def insert_contract():
        with default.kernel.store.transaction() as db:
            db.execute("INSERT INTO feishu_contracts VALUES(?, 'one_round', 2, 1)", (mission,))

    if existing == "contract":
        insert_contract()
    elif existing == "state":
        (default.root / mission).mkdir()
    else:
        prepare = PrivateBridge.prepare_start

        def raced_prepare(bridge, mid, goal, **options):
            insert_contract()
            return prepare(bridge, mid, goal, **options)

        monkeypatch.setattr(PrivateBridge, "prepare_start", raced_prepare)
    with pytest.raises((ValueError, Rejected)):
        native.start_original_window(**args)
    assert "peer" not in moment
    with default.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT 1 FROM feishu_projections WHERE mission=?", (mission,)).fetchone() is None


@pytest.mark.parametrize("failure", ["roster", "ack", "sender-timeout", "restoration"])
def test_wrong_pin_or_ambiguous_native_result_never_claims_restored(tmp_path, monkeypatch, failure):
    import field_native_start as native

    args, moment, authorized, _, _ = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(native, "admit_window", authorized)
    real_peer, real_route = args["project_prepared"], args["admission_route"]
    if failure == "roster":
        activation = json.loads(args["activation_plan"][0].read_bytes())
        roster_path = Path(activation["baseline"]["controller_config_path"])
        roster_path.chmod(0o600)
        with roster_path.open("ab") as changed:
            changed.write(b" ")
    elif failure == "ack":
        args["project_prepared"] = lambda packet, *, sender: dict(real_peer(packet, sender=sender), native_message="om_other")
    elif failure == "sender-timeout":
        def sender_timeout(packet, *, sender):
            real_peer(packet, sender=sender)
            raise TimeoutError("peer receipt lost")
        args["project_prepared"] = sender_timeout
    else:
        @contextmanager
        def unavailable_restore(bridge):
            with real_route(bridge):
                yield
            raise RuntimeError("original service did not restore")
        args["admission_route"] = unavailable_restore
    with pytest.raises((ValueError, RuntimeError, TimeoutError)):
        native.start_original_window(**args)
    assert moment == ([] if failure == "roster" else ["installed", "peer", "restored"])
    run = args["scratch"] / "A"
    assert (run / "admission.json").exists() is (failure == "restoration")
    assert not (run / "restored.json").exists()
