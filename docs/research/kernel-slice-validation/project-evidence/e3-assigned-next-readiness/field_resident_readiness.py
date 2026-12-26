"""Combine fresh resident controller facts with the original two-node E3 route."""

from copy import deepcopy
import json
from pathlib import Path

from activate_controller import _fresh
from field_admission import _require, load_prepared
from field_controller_readback import _local_workers, _mac_gateway, _ubuntu, _ubuntu_expected
from field_native_start import _activation_inputs, _sender_inputs
from field_resident_operator import _sha256
from prepare_activation import BASE, CLOSED, NEW_PUBLIC, RELEASE, _pinned


def _read_json(reference):
    path, pin = reference
    return json.loads(_pinned(Path(path), pin, private=True))


def _worker_authority(scratch, plan_sha256, activation_plan, sender_deployment):
    field, _ = load_prepared(scratch, plan_sha256)
    activation = _read_json(activation_plan)
    paths = _activation_inputs(field, activation_plan)
    _require(field["release"] == RELEASE and activation["baseline"]["controller_release"] == BASE
             and activation["controller_files"] == 96 and activation["worker_sha256"] == NEW_PUBLIC,
             "resident readiness requires the original 4f21 worker authority")
    _require(field["workers"] == {"mac": [NEW_PUBLIC, CLOSED], "ubuntu": [NEW_PUBLIC, CLOSED]}
             and field["models"].keys() == {"mac", "ubuntu"}
             and all(model.keys() == {"provider", "model"} and all(isinstance(value, str) and value.strip()
                                                                   for value in model.values())
                     for model in field["models"].values()),
             "original field plan lacks the exact two-node worker and model scope")
    template_path = Path(activation_plan[0]).with_name("prospective-template.json")
    # The historic stage is the authority for unchanged worker paths. The
    # resident may use the same bytes under its own versioned template path.
    worker_route = {"release": RELEASE, "template": _read_json((template_path, paths["template"][1]))}
    sender = _sender_inputs(sender_deployment, plan_sha256, activation_plan[1])
    return field, activation, worker_route, paths["roster"], sender


def _observed(read_controller, field, roster):
    # A provider may reuse its result object during the second read.
    actual = deepcopy(_fresh(read_controller))
    binding = actual["resident_controller"]
    store = actual["database_identity"]
    _require(actual["controller_authenticated"] is True and _sha256(actual["release"])
             and actual["release"] not in (BASE, RELEASE) and binding["release"] == actual["release"]
             and _sha256(binding["owner_instance_sha256"]) and _sha256(actual["history_sha256"])
             and type(actual["controller_pid"]) is int and actual["controller_pid"] > 1,
             "readback has no fresh authenticated resident process")
    _require(store == {"path": binding["database"], "device": binding["database_device"],
                       "inode": binding["database_inode"]}
             and store["path"] == roster["database"] and type(store["device"]) is int and store["device"] >= 0
             and type(store["inode"]) is int and store["inode"] > 0
             and actual["controller_roster_sha256"] == field["controller_roster_sha256"]
             and actual["default_template_sha256"] == field["default_template_sha256"],
             "authenticated resident store, roster or template differs from the original field plan")
    return actual


def _node(observed, model, workers):
    _require(observed["feishu"] == "connected" and all(observed[key] == value for key, value in model.items()),
             "configured Hermes model or Feishu route differs from the original field plan")
    return {key: observed[key] for key in ("provider", "model", "feishu")} | {"workers": workers}


def bind_resident_readiness(scratch, plan_sha256, *, activation_plan, sender_deployment, mac_profile,
                            read_controller, read_ubuntu, read_mac_gateway=_mac_gateway):
    """Return the read-only worker and gateway observation for resident start.

    Pass the local resident observer and the trusted scoped Ubuntu reader
    explicitly. Keep this call under the switch lock when used for launch and
    use the same sealed sender deployment for native submission. ACK-only
    recovery uses the local controller observer directly.
    """
    _require(all(callable(port) for port in (read_controller, read_ubuntu, read_mac_gateway)),
             "resident readiness requires independent controller and gateway readers")
    try:
        field, activation, route, roster_ref, sender = _worker_authority(
            scratch, plan_sha256, activation_plan, sender_deployment,
        )
        profile = Path(mac_profile)
    except (AttributeError, KeyError, OSError, TypeError) as error:
        raise ValueError("resident readiness lacks the sealed original field route") from error

    def read():
        try:
            roster = _read_json(roster_ref)
            before = _observed(read_controller, field, roster)
            mac_workers = _local_workers(activation, route)
            mac = _node(read_mac_gateway(profile, deepcopy(roster)), field["models"]["mac"], mac_workers)
            expected = _ubuntu_expected(activation, route, roster, field["models"]["ubuntu"], sender)
            peer = _ubuntu(read_ubuntu, expected)
            ubuntu_workers = [peer["worker_files"][role]["sha256"] for role in ("prospective", "closed")]
            ubuntu = _node(peer, field["models"]["ubuntu"], ubuntu_workers)
            after = _observed(read_controller, field, roster)
            _require(dict(before, checked_at_utc=after["checked_at_utc"]) == after
                     and _read_json(roster_ref) == roster and _local_workers(activation, route) == mac_workers,
                     "resident controller, ledger or worker changed during peer readback")
        except (AttributeError, KeyError, OSError, TypeError) as error:
            raise ValueError("missing resident worker or gateway readback") from error
        return dict(after, mac=mac, ubuntu=ubuntu, ubuntu_sender=peer["ubuntu_sender"],
                    worker_files={"mac": mac_workers, "ubuntu": ubuntu_workers})

    return read
