"""Verify the loaded E3 Ubuntu sender through an existing authenticated Gateway."""

import asyncio
import os
from pathlib import Path
import re
from secrets import token_hex
import socket
from struct import unpack
from time import monotonic

from field_loaded_sender import PLUGIN_KEY, RECEIPT_METHOD, _sha
from field_native_start import SENDER_PLUGIN_SHA256
from field_sender_startup_observer import _SCHEMA
from field_ubuntu_activation import OLD_PLUGIN, _pin, _process
from field_ubuntu_systemd import observe_unit


_IDENTIFY = b'{"protocol":1,"id":1,"verb":"identify"}\n'
_MAX_IDENTIFY = 524288
_TIMEOUT = 5


def _peer_identity(peer):
    if not hasattr(socket, "SO_PEERCRED"):
        raise ValueError("Linux control peer credentials are required")
    pid, uid, _ = unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return pid, uid


def _identify(home, process, uid):
    from hermes_cli.gateway_runtime import _endpoint
    from hermes_cli.gateway_runtime_discovery import _identify_response, connect_private

    # This is the installed direct discovery path. General discovery can inspect
    # an overlay or repair the permissions of a legacy lock on failed discovery.
    deadline = monotonic() + _TIMEOUT
    try:
        with connect_private(home, _TIMEOUT) as peer:
            if _peer_identity(peer) != (process["pid"], uid):
                raise ValueError("Ubuntu control peer differs from the exact systemd process")
            peer.sendall(_IDENTIFY)
            data = bytearray()
            while b"\n" not in data:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("discovery deadline")
                peer.settimeout(remaining)
                chunk = peer.recv(min(65536, _MAX_IDENTIFY + 1 - len(data)))
                if not chunk or len(chunk) + len(data) > _MAX_IDENTIFY:
                    raise ValueError("incomplete or oversized Gateway identify response")
                data.extend(chunk)
        identity = _identify_response(bytes(data))
    except (OSError, RuntimeError) as error:
        raise ValueError("could not read the authenticated Ubuntu gateway endpoint") from error
    result = _endpoint(identity, home, control_home=home)
    endpoint = result.endpoint
    if (result.state != "ready" or endpoint is None or endpoint.supervisor != "systemd"
            or endpoint.profile_id != str(home) or re.fullmatch(r"[0-9a-f]{32}", endpoint.instance_id) is None
            or identity.get("kind") != "hermes-gateway" or identity.get("hermes_home") != str(home)
            or identity.get("pid") != process["pid"] or identity.get("start_time") != process["start_time"]):
        raise ValueError("Ubuntu gateway endpoint differs from the exact launch profile and process")
    return endpoint


def _running_unit(system, process):
    actual = observe_unit()
    if (actual["state"] != "running" or actual["unit_sha256"] != system["unit_sha256"]
            or actual["uid"] != system["uid"] or actual["control_group"] != system["cgroup"]
            or actual["process"] != process or actual["job_pending"] is not False
            or actual["cgroup_empty"] is not False or type(actual["restart_count"]) is not int
            or actual["restart_count"] != 0):
        raise ValueError("Ubuntu systemd does not prove the exact clean Gateway process")
    return actual


async def _challenge(home, endpoint, nonce):
    from agent.runtime_scope import bind_state, scope_for_profile
    from hermes_cli.gateway_client import connect_gateway

    try:
        # The local attach needs the explicit launch home for ticket routing.
        # Supplying empty secrets avoids hydrating unrelated profile configuration.
        with bind_state(scope_for_profile(home), secrets={}, terminal=False):
            async with connect_gateway(endpoint=endpoint) as client:
                return await client.rpc(RECEIPT_METHOD, nonce=nonce, _timeout=_TIMEOUT)
    except (OSError, ValueError) as error:
        raise ValueError("could not challenge the read-only sender observer on the exact gateway") from error


def _read_load(source_sha256, *, system, process, manifest_sha256, approval_sha256):
    profile, uid = system["profile"], system["uid"]
    home = Path(profile)
    if (not isinstance(profile, str) or not home.is_absolute() or str(home) != profile or home.resolve() != home
            or (home / "gateway.lock").is_symlink()
            or type(uid) is not int or uid != os.getuid() or uid != os.geteuid() or not _process(process)
            or not all(_pin(pin) for pin in (system["unit_sha256"], manifest_sha256, approval_sha256))):
        raise ValueError("Ubuntu sender challenge requires an exact owner, profile, process and independent pins")
    before = _running_unit(system, process)
    endpoint = _identify(home, process, uid)
    nonce = token_hex(32)
    proof = asyncio.run(_challenge(home, endpoint, nonce))
    expected = {
        "schema": _SCHEMA, "method": RECEIPT_METHOD, "nonce": nonce, "approval_sha256": approval_sha256,
        "profile_sha256": _sha(profile.encode()), "plugin_key": PLUGIN_KEY, "manifest_sha256": manifest_sha256,
        "origin_sha256": _sha(str(home / "plugins" / PLUGIN_KEY / "__init__.py").encode()),
        "loaded_plugin_sha256": source_sha256, "source_cache_safe": True,
        "unit_sha256": system["unit_sha256"], "process": process,
    }
    if (not isinstance(proof, dict) or proof.keys() != (expected.keys() | {"load_id"})
            or proof["source_cache_safe"] is not True or not _process(proof["process"])
            or not _pin(proof["load_id"]) or proof["load_id"] == "0" * 64
            or any(proof[key] != value for key, value in expected.items())):
        raise ValueError("Ubuntu loaded sender receipt differs from the exact version and challenge")
    if _identify(home, process, uid) != endpoint:
        raise ValueError("Ubuntu gateway runtime instance changed during the sender challenge")
    if _running_unit(system, process) != before:
        raise ValueError("Ubuntu systemd observation changed during the sender challenge")
    return dict(proof, runtime_instance_id=endpoint.instance_id, authority_epoch=endpoint.authority_epoch, uid=uid)


def read_candidate_load(*, system, process, manifest_sha256, approval_sha256):
    """Read a live observer proof for the sealed candidate sender."""
    return _read_load(SENDER_PLUGIN_SHA256, system=system, process=process,
                      manifest_sha256=manifest_sha256, approval_sha256=approval_sha256)


def read_baseline_load(*, system, process, manifest_sha256, approval_sha256):
    """Read a live observer proof for the sealed predecessor sender."""
    return _read_load(OLD_PLUGIN, system=system, process=process,
                      manifest_sha256=manifest_sha256, approval_sha256=approval_sha256)
