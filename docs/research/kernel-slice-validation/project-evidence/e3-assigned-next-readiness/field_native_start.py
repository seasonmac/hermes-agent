"""Attach the original native Feishu projection to one frozen field admission."""

from datetime import UTC, datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
from time import monotonic, sleep

from field_admission import _canonical, _require, _sha, _write, admit_window, load_prepared
from field_score import _pinned_bytes


SENDER_PLUGIN_SHA256 = "48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980"


class _AdmissionRoute:
    def __init__(self, default, scoped):
        self.default = default
        self.scoped = scoped
        self.original_text = None

    def __getattr__(self, name):
        return getattr(self.default, name)

    def inbound(self, node, original):
        text = original.get("text")
        bridge = self.default
        if node == self.lead and isinstance(text, str) and text.strip() == self.original_text:
            bridge = self.scoped
        return bridge.inbound(node, original)


def _private_config(path, pin):
    path = Path(path)
    info = path.lstat()
    _require(info.st_uid == os.getuid() and not (info.st_mode & 0o077),
             "native start needs the owner-private controller configuration")
    return json.loads(_pinned_bytes(path, pin))


def _activation_inputs(plan, activation_plan):
    try:
        activation = _private_config(*activation_plan)
        baseline, destinations, artifacts = (activation[key] for key in ("baseline", "destinations", "artifacts"))
        paths = {
            "roster": (baseline["controller_config_path"], baseline["controller_config_sha256"]),
            "policy": (destinations["policy"], artifacts["prospective-policy.json"]),
            "template": (destinations["template"], artifacts["prospective-template.json"]),
        }
        _require(activation["schema"] == "hermes-e3-4f21-activation-preparation-v1"
                 and activation["activation_ready"] is False and activation["candidate_release"] == plan["release"]
                 and paths["roster"][1] == plan["controller_roster_sha256"]
                 and paths["template"][1] == plan["default_template_sha256"]
                 and all(Path(path).is_absolute() for path, _ in paths.values()),
                 "sealed activation plan differs from the original field admission")
    except (KeyError, TypeError, OSError) as error:
        raise ValueError("missing or invalid sealed field activation plan") from error
    return paths


def _writer_identity(process):
    return (isinstance(process, dict) and process.keys() == {"pid", "invocation_sha256"}
            and type(process["pid"]) is int and process["pid"] > 0
            and isinstance(process["invocation_sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", process["invocation_sha256"]) is not None
            and process["invocation_sha256"] != "0" * 64)


def _sender_inputs(binding, plan_sha256, activation_plan_sha256):
    try:
        path, pin = binding
        deployment = _private_config(path, pin)
        journal = PurePosixPath(deployment["journal_directory"])
        previous, active = deployment["previous_process"], deployment["active_process"]
        _require(deployment["schema"] == "hermes-e3-ubuntu-sender-deployment-v1"
                 and deployment["authorized"] is True and deployment["node"] == "ubuntu"
                 and deployment["field_plan_sha256"] == plan_sha256
                 and deployment["activation_plan_sha256"] == activation_plan_sha256
                 and deployment["service"] == "hermes-gateway.service"
                 and deployment["plugin_sha256"] == SENDER_PLUGIN_SHA256
                 and journal.anchor == "/" and journal.name == "mission-feishu-gateway"
                 and ".." not in journal.parts and str(journal) == deployment["journal_directory"]
                 and _writer_identity(previous) and _writer_identity(active)
                 and previous["pid"] != active["pid"]
                 and previous["invocation_sha256"] != active["invocation_sha256"],
                 "Ubuntu sender deployment differs from the authorized candidate or prior writer")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError("missing or invalid Ubuntu sender deployment binding") from error
    source = {"plugin_path": str(journal / "__init__.py"), "plugin_sha256": SENDER_PLUGIN_SHA256,
              "journal_directory": str(journal)}
    return {"deployment_sha256": pin, "node": "ubuntu", "service": deployment["service"],
            "previous_process": previous, "active_process": active, "cli": source}


def _require_current_sender(actual, binding, started, finished):
    try:
        observed = datetime.fromisoformat(actual["checked_at_utc"])
        feishu = actual["feishu"]
        _require(observed.tzinfo is not None and started <= observed <= finished
                 and actual["authenticated"] is True and actual["node"] == binding["node"]
                 and actual["service"] == binding["service"]
                 and actual["retired_process"] == binding["previous_process"]
                 and actual["active_writers"] == [dict(binding["cli"], process=binding["active_process"])]
                 and actual["cli"] == binding["cli"] and feishu["state"] == "connected"
                 and type(feishu["writer_pid"]) is int and feishu["writer_pid"] == binding["active_process"]["pid"]
                 and feishu["heartbeat_current"] is True,
                 "Ubuntu sender is stale or differs from the authorized single writer")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("missing or invalid authenticated Ubuntu sender readback") from error


def _contracts(db):
    return dict(db.execute("SELECT mission,contract FROM private_group_jobs"))


def _queued_job(bridge, mission):
    deadline = monotonic() + 50
    while True:
        with bridge.kernel.store.transaction(write=False) as db:
            if db.execute("SELECT 1 FROM private_group_jobs WHERE mission=?", (mission,)).fetchone():
                return
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("original native admission requires reconciliation")
        sleep(min(remaining, 0.2))


def _original_proof(bridge, mission, goal, projection, trigger):
    from private_prior_demand import SNAPSHOT, audit_snapshot

    with bridge.kernel.store.transaction(write=False) as db:
        job, = db.execute("SELECT contract,trigger FROM private_group_jobs WHERE mission=?", (mission,)).fetchall()
        native = db.execute("""SELECT id,source,target,body,platform_message,received FROM feishu_projections
                               WHERE mission=? AND kind='start'""", (mission,)).fetchall()
        _require([tuple(row) for row in native] == [(projection, "ubuntu", "mac", goal, trigger, trigger)]
                 and job["trigger"] == trigger, "controller and peer disagree on the original native start")
        frozen = json.loads(job["contract"])
        audit_snapshot(db, frozen)
        ref = frozen.pop(SNAPSHOT, {})
        expected = dict(bridge.template, mission=mission, goal=goal)
        _require(frozen == expected and ref.get("origin") == mission,
                 "native admission did not freeze the exact window template")
        row, = db.execute("SELECT body FROM private_demand_snapshots WHERE mission=?", (mission,)).fetchall()
        snapshot = json.loads(row["body"])
        _require(snapshot["entries"] == [] and snapshot["round_counts"] == {}
                 and ref["sha256"] == _sha(_canonical(snapshot)),
                 "native admission has no matching empty prior-demand snapshot")
        _require(not os.path.lexists(bridge.root / mission), "native admission already dispatched private work")
    return {"mission": mission, "received_at": datetime.now(UTC).isoformat(),
            "contract_sha256": _sha(job["contract"].encode()), "projection_id": projection,
            "trigger_message_id": trigger, "prior_entries": 0, "prior_rounds": 0, "pre_dispatch": True}


def _start(scratch, plan, window, paths, sender, admission_route, project_prepared):
    from private_feishu_service import PrivateBridge

    scoped_input = (window["template_path"], window["template_sha256"])
    config, policy, template = (_private_config(*paths[name]) for name in ("roster", "policy", "template"))
    scoped_template = _private_config(*scoped_input)
    mission, goal = window["mission"], window["goal"]
    _require(config.get("lead") == "mac" and set(config["nodes"]) == {"mac", "ubuntu"},
             "native start differs from the frozen peer route")
    _require(policy.get("template") == paths["template"][0],
             "activated policy points outside the frozen default template destination")
    default = PrivateBridge(config, policy)
    scoped = PrivateBridge(config, dict(policy, mission_prefix=mission, template=str(window["template_path"])))
    _require(default.template == template and scoped.template == scoped_template,
             "native start template changed before route installation")
    route = _AdmissionRoute(default, scoped)
    folder = scratch / window["id"]
    proof = None
    with admission_route(route):
        with default.kernel.store.transaction(write=False) as db:
            prior = _contracts(db)
            existing = db.execute("""SELECT EXISTS(SELECT 1 FROM feishu_projections WHERE mission=?)
                                     OR EXISTS(SELECT 1 FROM feishu_contracts WHERE mission=?)""",
                                  (mission, mission)).fetchone()[0]
            _require(mission not in prior and not existing and not os.path.lexists(scoped.root / mission),
                     "original native start already exists; reconcile it")
        for path, pin in (*paths.values(), scoped_input):
            _pinned_bytes(Path(path), pin)
        prepared = default.prepare_start(mission, goal, policy="agent_directed",
                                         budget=config.get("budget", 1000000), reserve=config.get("reserve", 10000))
        projection = prepared["uuid"]
        route.original_text = f"[MissionBridge {projection}]\n{goal}"
        peer = config["nodes"]["ubuntu"]
        _require(prepared["projection_id"] == projection and prepared["text"] == route.original_text
                 and prepared["chat_id"] == peer["chat_id"] and prepared["mention_id"] == peer["peer_mention_id"],
                 "native prepared projection differs from the frozen peer start")
        ack = project_prepared(prepared, sender=sender)
        trigger = ack.get("native_message") if isinstance(ack, dict) else None
        _require(isinstance(trigger, str) and trigger.startswith("om_") and len(trigger) > 3
                 and type(ack.get("recorded")) is int and ack["recorded"] == 1 and ack.get("projection_id") == projection,
                 "peer did not return the recorded ACK for the original native start")
        _queued_job(default, mission)
        admitted = _original_proof(scoped, mission, goal, projection, trigger)
        admitted["sender_deployment_sha256"] = sender["deployment_sha256"]
        _write(folder / "admission.json", _canonical(admitted))
        proof = admitted
    _require(proof is not None, "original native admission requires reconciliation")
    with default.kernel.store.transaction(write=False) as db:
        now = _contracts(db)
        _require(now.keys() - prior.keys() == {mission} and all(now.get(m) == c for m, c in prior.items())
                 and _sha(now[mission].encode()) == proof["contract_sha256"],
                 "private queue changed outside the one original admission")
    _write(folder / "restored.json", _canonical({
        "restored_at": datetime.now(UTC).isoformat(), "original_plist": True, "original_template": True,
        "original_release": plan["release"], "prior_private_contracts": len(prior),
    }))
    return proof


def start_original_window(scratch, plan_sha256, label, *, original_go, activation_plan, sender_deployment, read_runtime,
                          admission_route, project_prepared):
    """Run the native start behind the existing one-attempt gate.

    The operator supplies the independently retained GO and the exact
    prepare_activation plan, each as (path, SHA-256). sender_deployment is
    the same pair for a separate owner-private authorized Ubuntu rollout,
    with the exact field and activation plan pins, service, canonical
    journal directory, plugin digest and previous/active PID and SHA-256
    of the systemd InvocationID. The A/B plans and GO scopes stay intact.
    read_runtime reports the active Mac policy path/digest and ubuntu_sender
    from the trusted authenticated routes during this call. The Ubuntu data
    identifies every active writer to that journal, the retired prior
    process, the current connected Feishu heartbeat for the active PID,
    and the CLI path/digest/journal. The daemon digest must attest
    the loaded bundle of the authorized replacement process. An on-disk
    file hash alone does not attest the running writer. checked_at_utc is
    the local collector's observation time for the fresh remote readback.
    admission_route installs the supplied Bridge with no job dispatcher. Its
    context must restore and verify the original service on exit and raise if
    the original plist, release, template or authenticated health differs.
    project_prepared uses the targeted Ubuntu CLI once with its supplied
    sender selector. Its trusted binding must hold that process and CLI
    identity through invocation and return the original projection_id,
    native_message and recorded fields from the peer's ACK.
    An exception leaves the existing durable attempt for reconciliation.
    """
    scratch = Path(scratch)
    plan, _ = load_prepared(scratch, plan_sha256)
    paths = _activation_inputs(plan, activation_plan)
    sender = _sender_inputs(sender_deployment, plan_sha256, activation_plan[1])

    def read_bound_runtime():
        started = datetime.now(UTC)
        runtime = read_runtime()
        finished = datetime.now(UTC)
        _require((runtime.get("active_policy_path"), runtime.get("active_policy_sha256")) == paths["policy"],
                 "fresh authenticated runtime policy differs from the sealed activation plan")
        _require_current_sender(runtime.get("ubuntu_sender"), sender, started, finished)
        return runtime

    def native_start(window):
        return _start(scratch, plan, window, paths, sender, admission_route, project_prepared)

    return admit_window(scratch, plan_sha256, label, original_go=original_go,
                        read_runtime=read_bound_runtime, native_start=native_start)
