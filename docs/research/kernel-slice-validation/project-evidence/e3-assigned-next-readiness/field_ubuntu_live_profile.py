"""Read the exact Ubuntu Gateway launch profile without changing its service state."""

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
from time import monotonic

from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_activation import OLD_PLUGIN, _absolute, _pin, _process
from field_ubuntu_observer_readback import _peer_identity, read_baseline_load, read_candidate_load
from field_ubuntu_systemd import observe_unit


_UNIT_KEYS = ("state", "process", "uid", "unit_sha256", "control_group", "cgroup_empty", "job_pending", "restart_count")
_TIMEOUT = 5
_MAX_CONTROL_RESPONSE = 524288


def _control(home, process, uid, verb):
    from hermes_cli.gateway_runtime_discovery import _identify_response, connect_private

    deadline = monotonic() + _TIMEOUT
    try:
        with connect_private(home, _TIMEOUT) as peer:
            if _peer_identity(peer) != (process["pid"], uid):
                raise ValueError("Ubuntu control peer differs from the exact systemd PID and UID")
            peer.sendall(json.dumps({"protocol": 1, "id": 1, "verb": verb}).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Ubuntu control read deadline")
                peer.settimeout(remaining)
                chunk = peer.recv(min(65536, _MAX_CONTROL_RESPONSE + 1 - len(data)))
                if not chunk or len(chunk) + len(data) > _MAX_CONTROL_RESPONSE:
                    raise ValueError("incomplete or oversized Ubuntu control response")
                data.extend(chunk)
        return _identify_response(bytes(data))
    except OSError as error:
        raise ValueError("could not read the authenticated Ubuntu control peer") from error


def _identity(result, system, process):
    roster = result.get("served_profiles")
    instance, epoch, primary = (result.get(field) for field in ("instance_id", "authority_epoch", "profile"))
    if (result.get("supervisor") != "systemd" or result.get("kind") != "hermes-gateway"
            or result.get("state") not in {"ready", "draining"}
            or type(result.get("runtime_protocol")) is not int or result["runtime_protocol"] != 1
            or result.get("hermes_home") != system["profile"] or result.get("pid") != process["pid"]
            or result.get("start_time") != process["start_time"] or not isinstance(instance, str)
            or re.fullmatch(r"[0-9a-f]{32}", instance) is None or type(epoch) is not int or epoch <= 0
            or not isinstance(primary, str) or not primary or not isinstance(roster, list)
            or any(not isinstance(profile, dict) or not isinstance(profile.get("home"), str)
                   or profile.get("profile_id") != profile["home"] for profile in roster)
            or sorted(profile["home"] for profile in roster) != sorted(system["profiles"])):
        raise ValueError("Ubuntu control identity differs from the exact running process or profile roster")
    return instance, epoch, primary, result["state"]


def _running_status(status, work, system, process, primary, identity_state):
    from gateway.status import runtime_status_is_stale

    pid, stamp = process["pid"], process["start_time"]
    labels = [primary if home == system["profile"] else Path(home).name for home in system["profiles"]]
    state, reported = status.get("gateway_state"), status.get("served_profiles")
    current_work = work.get("active_work")
    counts = status.get("active_agents"), work.get("active_agents")
    if (status.get("hermes_home") != system["profile"] or status.get("pid") != pid
            or status.get("answering_pid") != pid or status.get("start_time") != stamp or work.get("pid") != pid
            or state not in {"running", "draining"} or identity_state == "draining" and state != "draining"
            or not isinstance(reported, list) or not all(isinstance(label, str) for label in reported)
            or len(set(labels)) != len(labels) or sorted(reported) != sorted(labels)
            or any(type(count) is not int or count < 0 for count in counts)
            or not isinstance(current_work, list) or type(status.get("restart_requested")) is not bool):
        raise ValueError("Ubuntu native status or active work differs from the exact running profile")
    platforms = status.get("platforms")
    feishu = platforms.get("feishu") if isinstance(platforms, dict) else None
    if (not isinstance(feishu, dict) or feishu.get("state") != "connected"
            or feishu.get("writer_pid") != pid or feishu.get("writer_start_time") != stamp
            or runtime_status_is_stale(status) or datetime.fromisoformat(status["updated_at"]) > datetime.now(UTC)):
        raise ValueError("Ubuntu Feishu writer is disconnected, stale or from a different process")
    return state, max(*counts, len(current_work))


def _exclusive_writer(reader, system, process):
    if reader is None:
        return False
    evidence = reader(system, process)
    expected = {"uid": system["uid"], "profile": system["profile"], "process": process}
    if (not isinstance(evidence, dict) or evidence.keys() != expected.keys() | {
        "feishu_app_lock_sha256", "sender_cli_absent"
    }):
        return False
    pin = evidence["feishu_app_lock_sha256"]
    return (all(evidence[key] == value for key, value in expected.items()) and type(evidence["uid"]) is int
            and _process(evidence["process"]) and _pin(pin) and pin != "0" * 64
            and evidence["sender_cli_absent"] is True)


def _profile_home(system):
    profile, uid = system["profile"], system["uid"]
    if (not isinstance(profile, str) or not _absolute(profile) or not isinstance(system["profiles"], list)
            or not all(isinstance(home, str) and _absolute(home) for home in system["profiles"])
            or system["profiles"].count(profile) != 1 or len(set(system["profiles"])) != len(system["profiles"])
            or type(uid) is not int or uid != os.getuid() or uid != os.geteuid()):
        raise ValueError("Ubuntu live profile requires the exact local owner and profile roster")
    home = Path(profile)
    if home.resolve() != home:
        raise ValueError("Ubuntu live profile path is not canonical")
    return home


def read_live_profile(system, unit, *, role="stock", manifest_sha256=None, approval_sha256=None, read_writer=None):
    """Read control and writer evidence for running maintenance phases.

    read_writer independently verifies the native lock and absence of another
    sender. Its result binds uid, profile, process, feishu_app_lock_sha256
    and sender_cli_absent. A ready observer role requires its own sealed pins.
    """
    home, uid = _profile_home(system), system["uid"]
    if (role not in {"stock", "baseline", "candidate"}
            or role != "stock" and not all(_pin(pin) for pin in (manifest_sha256, approval_sha256))):
        raise ValueError("Ubuntu observer load requires an exact pinned role and approval")
    process = unit.get("process")
    expected = {"uid": uid, "process": process, "state": "running", "unit_sha256": system["unit_sha256"],
                "control_group": system["cgroup"], "cgroup_empty": False, "job_pending": False}
    native = observe_unit()
    if (not _process(process) or any(unit.get(key) != value for key, value in expected.items())
            or any(native[key] != unit.get(key) for key in _UNIT_KEYS)):
        raise ValueError("Ubuntu systemd does not prove the exact running profile process")
    identify = _identity(_control(home, process, uid, "identify"), system, process)
    instance, epoch, primary, identity_state = identify
    status = _control(home, process, uid, "status")
    work = _control(home, process, uid, "active-work")
    state, active = _running_status(status, work, system, process, primary, identity_state)
    loaded = None
    if state == "running" and role != "stock":
        reader, source = (read_baseline_load, OLD_PLUGIN) if role == "baseline" else (read_candidate_load, SENDER_PLUGIN_SHA256)
        proof = reader(system=system, process=process, manifest_sha256=manifest_sha256, approval_sha256=approval_sha256)
        if (proof.get("loaded_plugin_sha256") != source or proof.get("source_cache_safe") is not True
                or proof.get("runtime_instance_id") != instance or proof.get("authority_epoch") != epoch
                or proof.get("uid") != uid or proof.get("process") != process):
            raise ValueError("Ubuntu observer load changed identity during native control readback")
        loaded = source
    exclusive = _exclusive_writer(read_writer, system, process)
    if _identity(_control(home, process, uid, "identify"), system, process) != identify:
        raise ValueError("Ubuntu control runtime changed during native profile readback")
    if observe_unit() != native:
        raise ValueError("Ubuntu systemd changed during native profile readback")
    return {
        "system": dict(system), "process": dict(process), "exclusive_writer": exclusive,
        "source_cache_safe": True if loaded is not None else None, "loaded_plugin_sha256": loaded,
        "active_agents": active, "restart_requested": status["restart_requested"],
        "heartbeat": {"connected": True, "fresh": True, "pid": process["pid"], "start_time": process["start_time"]},
    }


def _stopped_unit(system, offered, retiring):
    if not isinstance(retiring, (list, tuple)) or not retiring or not all(map(_process, retiring)):
        raise ValueError("Ubuntu readback requires exact stopped unit retiree identities")
    pids = sorted(process["pid"] for process in retiring)
    if len(set(pids)) != len(pids):
        raise ValueError("Ubuntu readback requires distinct stopped unit retirees")
    expected = {"uid": system["uid"], "state": "stopped", "process": None, "unit_sha256": system["unit_sha256"],
                "control_group": system["cgroup"], "cgroup_empty": True, "job_pending": False, "retired_pids": pids}
    retirees = tuple(dict(process, control_group=system["cgroup"]) for process in retiring)
    native = observe_unit(retiring=retirees)
    for proof in (offered, native):
        if (any(proof.get(key) != value for key, value in expected.items())
                or proof.get("cgroup_empty") is not True or proof.get("job_pending") is not False
                or type(proof.get("uid")) is not int or any(type(pid) is not int for pid in proof["retired_pids"])
                or type(proof.get("restart_count")) is not int or proof["restart_count"] < 0):
            raise ValueError("Ubuntu systemd does not prove the exact stopped profile and all retirees")
    if offered["restart_count"] != native["restart_count"]:
        raise ValueError("Ubuntu restart count changed before stopped profile readback")
    return native, retirees


def _stopped_exclusivity(reader, scope, retiring, fence_pin):
    if reader is None:
        return False
    proof = reader(dict(scope, profiles=list(scope["profiles"])), tuple(dict(process) for process in retiring))
    expected = {**scope, "retired_pids": sorted(process["pid"] for process in retiring),
                "sender_fence_sha256": fence_pin, "all_profile_gateways_absent": True, "sender_cli_absent": True}
    return (isinstance(proof, dict) and proof == expected and proof["all_profile_gateways_absent"] is True
            and proof["sender_cli_absent"] is True and type(proof["uid"]) is int
            and all(type(pid) is int for pid in proof["retired_pids"]))


def _stopped_startup(reader, scope, role, manifest, approval):
    if reader is None:
        return None
    proof = reader(dict(scope, profiles=list(scope["profiles"])))
    source = OLD_PLUGIN if role == "baseline" else SENDER_PLUGIN_SHA256
    expected = dict(scope, source_sha256=source, manifest_sha256=manifest, approval_sha256=approval, source_cache_safe=True)
    if isinstance(proof, dict) and proof == expected and proof["source_cache_safe"] is True and type(proof["uid"]) is int:
        return True
    return None


def read_stopped_profile(system, unit, *, retiring, sender_fence_sha256=None, read_quiescence=None,
                         role="stock", manifest_sha256=None, approval_sha256=None, read_startup=None):
    """Read a stopped profile between observations of its exact unit and retirees.

    The trusted quiescence reader verifies native profile owners and controlled
    sender exclusion under the independently pinned shared fence. The trusted
    startup reader verifies the prospective source-loading path for the pinned
    observer role. No control socket is queried while stopped. Stock restart
    obligations are checked separately.
    """
    _profile_home(system)
    if read_quiescence is not None and (not callable(read_quiescence) or not _pin(sender_fence_sha256)
                                        or sender_fence_sha256 == "0" * 64):
        raise ValueError("Ubuntu stopped exclusivity requires an independent exact sender fence")
    if (role not in {"stock", "baseline", "candidate"}
            or read_startup is not None and (not callable(read_startup) or role == "stock"
                                             or not all(_pin(pin) for pin in (manifest_sha256, approval_sha256)))):
        raise ValueError("Ubuntu stopped startup source requires an exact observer role and grant")
    native, retirees = _stopped_unit(system, unit, retiring)
    scope = {key: system[key] for key in ("uid", "profile", "profiles", "unit_sha256", "cgroup")}
    exclusive = _stopped_exclusivity(read_quiescence, scope, retiring, sender_fence_sha256)
    prospective = _stopped_startup(read_startup, scope, role, manifest_sha256, approval_sha256)
    if observe_unit(retiring=retirees) != native:
        raise ValueError("Ubuntu systemd changed during stopped profile readback")
    return {"system": dict(system), "process": None, "exclusive_writer": exclusive, "source_cache_safe": prospective,
            "active_agents": 0, "restart_requested": False, "heartbeat": None, "loaded_plugin_sha256": None}
