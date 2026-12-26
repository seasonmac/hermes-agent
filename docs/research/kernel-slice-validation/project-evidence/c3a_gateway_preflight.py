"""Observe an existing C3a ordinary-work owner using only its local control socket.

Run from the Hermes checkout with PYTHONPATH set to that checkout. Supply the
approved profile home and the full source SHA recorded for its intended install.
This observation covers installed identity and control scope. The authenticated
WebSocket capability and original Mission recovery require separate evidence.
"""

import argparse
import json
from pathlib import Path
import re

from gateway.status import runtime_status_is_stale
from hermes_cli.gateway_client import GatewayClientError, private_control_query
from hermes_cli.gateway_runtime_discovery import _identify_response


class PreflightRefused(ValueError):
    """Bounded refusal suitable for the private operator log."""


def _read_control(home, verb):
    request = {"verb": verb, "protocol": 1, "id": 1}
    try:
        return _identify_response(private_control_query(home, json.dumps(request).encode() + b"\n"))
    except (GatewayClientError, OSError, ValueError) as error:
        raise PreflightRefused("gateway_control_unavailable") from error


def _process(record):
    pid, start = record.get("pid"), record.get("start_time")
    if (record.get("kind") != "hermes-gateway" or type(pid) is not int or pid <= 0
            or type(start) is not int or start <= 0):
        raise PreflightRefused("gateway_process_identity_unavailable")
    return pid, start


def _code(record, expected_sha):
    version = record.get("code_version")
    if record.get("code_sha") != expected_sha or not isinstance(version, str) or not version.strip():
        raise PreflightRefused("gateway_code_mismatch")
    return version


def _owner(identity, profile, expected_sha):
    if (identity.get("hermes_home") != profile or identity.get("parked_profiles", {}) != {}
            or identity.get("served_profiles") != [{"home": profile, "profile_id": profile}]):
        raise PreflightRefused("gateway_profile_scope")
    capabilities = identity.get("capabilities")
    if (identity.get("state") != "ready" or type(identity.get("runtime_protocol")) is not int
            or identity["runtime_protocol"] != 1 or not isinstance(capabilities, list)
            or "session-authority-v1" not in capabilities):
        raise PreflightRefused("gateway_runtime_not_ready")
    instance, epoch = identity.get("instance_id"), identity.get("authority_epoch")
    if not isinstance(instance, str) or not instance.strip() or type(epoch) is not int or epoch <= 0:
        raise PreflightRefused("gateway_process_identity_unavailable")
    return _process(identity), instance, epoch, _code(identity, expected_sha)


def observe(profile_home, *, expected_code_sha):
    """Return point-in-time evidence for one already-running, dedicated profile."""
    if not isinstance(expected_code_sha, str) or re.fullmatch(r"[0-9a-f]{40}", expected_code_sha) is None:
        raise PreflightRefused("invalid_expected_code_sha")
    try:
        home = Path(profile_home).expanduser().resolve(strict=True)
    except OSError as error:
        raise PreflightRefused("gateway_profile_unavailable") from error

    profile = str(home)
    before = _owner(_read_control(home, "identify"), profile, expected_code_sha)
    process, instance, epoch, version = before
    status = _read_control(home, "status")
    if (_process(status) != process or type(status.get("answering_pid")) is not int
            or status["answering_pid"] != process[0]):
        raise PreflightRefused("gateway_instance_changed")
    if _code(status, expected_code_sha) != version:
        raise PreflightRefused("gateway_code_mismatch")
    if (status.get("hermes_home") != profile or status.get("platforms") != {}
            or status.get("served_profiles", []) != [] or status.get("parked_profiles", {}) != {}):
        raise PreflightRefused("gateway_profile_scope")
    if (status.get("gateway_state") != "running" or status.get("restart_requested") is not False
            or runtime_status_is_stale(status)):
        raise PreflightRefused("gateway_runtime_not_ready")
    if _owner(_read_control(home, "identify"), profile, expected_code_sha) != before:
        raise PreflightRefused("gateway_instance_changed")
    return {
        "schema": "hermes-c3a-gateway-preflight-v1", "profile_home": profile,
        "pid": process[0], "start_time": process[1], "instance_id": instance, "authority_epoch": epoch,
        "code_sha": expected_code_sha, "code_version": version, "status_updated_at": status["updated_at"],
        "control_scope_verified": True, "lookup_capability_verified": False,
        "ordinary_mission_recovery_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-home", type=Path, required=True)
    parser.add_argument("--expected-code-sha", required=True)
    args = parser.parse_args(argv)
    try:
        report = observe(args.profile_home, expected_code_sha=args.expected_code_sha)
    except PreflightRefused as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
