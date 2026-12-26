"""Dispatch or reconcile one bound ordinary Mission Attempt as the local Gateway owner.

The operator's selected node is the local deployment label. The binding's authority
is the canonical profile home as reported by Gateway, and survives owner restarts.
The local control socket authenticates the OS account and mints a new, profile- and
instance-bound ticket for each operation.
"""

import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from websockets.exceptions import WebSocketException

from agent.runtime_scope import bind_state, scope_for_profile
from collab_runtime.kernel import Kernel
from collab_runtime.runner import NativeRoutes, dispatch, reconcile
from collab_runtime.store import Rejected
from gateway.owner_identity import host_owner_subject
from hermes_cli.gateway_client import (
    DEFAULT_RPC_TIMEOUT, GatewayClientError, GatewayRPCError, connect_gateway, private_control_query,
)
from hermes_cli.gateway_runtime import discover_gateway_endpoint
from hermes_cli.gateway_runtime_discovery import DiscoveryError, _identify_response
from hermes_state_local import POLICY_PREFIX


LOOKUP_CAPABILITY = "prompt-receipt-lookup-v1"
PRIVATE_MISSION_TABLES = (
    ("private_group_jobs", "mission"),
    ("private_parent_plans", "parent"),
    ("private_child_assignments", "child"),
)


def _require_v6(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 6:
        raise Rejected("expected_existing_v6_ledger")


def _require_ordinary(kernel, mission):
    with kernel.store.transaction(write=False) as db:
        _require_v6(db)
        for table, key in PRIVATE_MISSION_TABLES:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if exists and db.execute(f"SELECT 1 FROM {table} WHERE {key}=?", (mission,)).fetchone():
                raise Rejected("private_mission_scope")


def _require_local_route(endpoint, profile, binding):
    # This operator runs on a dedicated ordinary-work owner. A mixed owner can
    # move the same Session onto a messaging lane without changing its ID.
    if endpoint.control_home is not None:
        raise Rejected("gateway_local_scope")
    status_request = b'{"protocol":1,"id":1,"verb":"status"}\n'
    try:
        status = _identify_response(private_control_query(profile, status_request))
    except ValueError as error:
        raise Rejected("gateway_local_scope") from error
    if (type(status.get("pid")) is not int or status["pid"] <= 0 or status.get("answering_pid") != status["pid"]
            or status.get("hermes_home") != str(profile) or status.get("gateway_state") != "running"
            or status.get("platforms") != {} or status.get("served_profiles", []) != []):
        raise Rejected("gateway_local_scope")
    target = binding.native_target
    try:
        with closing(sqlite3.connect((profile / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
            exact = db.execute(
                """SELECT 1 FROM sessions s JOIN state_meta m ON m.key = ?
                   WHERE s.id = ? AND s.chat_id = s.id AND json_valid(m.value)
                     AND json_extract(m.value, '$.profile_id') = ?
                     AND json_extract(m.value, '$.principal_id') = ?
                     AND json_extract(m.value, '$.session_id') = s.id
                     AND json_extract(m.value, '$.entry.session_id') = s.id
                     AND json_extract(m.value, '$.entry.origin.chat_id') = s.id
                     AND json_extract(m.value, '$.entry.origin.platform') = 'local'
                     AND json_extract(m.value, '$.route') = s.session_key""",
                (POLICY_PREFIX + target, target, binding.authority, binding.submission_principal),
            ).fetchone()
    except sqlite3.Error as error:
        raise Rejected("gateway_local_scope") from error
    if exact is None:
        raise Rejected("gateway_local_scope")


async def _call(client, method, **params):
    try:
        return await client.rpc(method, **params)
    except GatewayRPCError as error:
        code = error.code if type(error.code) is int else "unspecified"
        raise Rejected(f"gateway_rpc_refused:{method}:{code}") from error
    except (GatewayClientError, OSError, WebSocketException) as error:
        raise ConnectionError("gateway_transport_unavailable") from error


async def _identify(client, endpoint):
    reply = await _call(client, "runtime.describe")
    if not isinstance(reply, dict):
        raise Rejected("gateway_identity_mismatch")
    epoch = reply.get("authority_epoch")
    if (
        reply.get("profile_id") != endpoint.profile_id
        or reply.get("instance_id") != endpoint.instance_id
        or type(epoch) is not int or epoch <= 0
        or (endpoint.control_home is None and epoch != endpoint.authority_epoch)
    ):
        raise Rejected("gateway_identity_mismatch")
    capabilities = reply.get("capabilities")
    if not isinstance(capabilities, list) or LOOKUP_CAPABILITY not in capabilities:
        raise Rejected("gateway_lookup_unsupported")
    return epoch


async def _submit_bound(client, binding, epoch, params):
    session = await _call(client, "session.resume", session_id=binding.native_target, omit_messages=True)
    if (not isinstance(session, dict) or session.get("session_id") != binding.native_target
            or type(session.get("authority_epoch")) is not int or session["authority_epoch"] != epoch
            or not isinstance(session.get("subscription_id"), str) or not session["subscription_id"]):
        raise Rejected("gateway_session_mismatch")
    return await _call(client, "prompt.submit", **params)


def _native_operation(kernel, operation, attempt, binding, rpc):
    route = NativeRoutes({("hermes", binding.node, binding.authority): rpc})
    if operation == "dispatch":
        # A concurrent operator can claim or complete the attempt before this call.
        return dispatch(kernel, attempt.attempt_id, route) or kernel.attempt(attempt.attempt_id).state
    outcomes = reconcile(kernel, attempt.mission, route, attempt_id=attempt.attempt_id)
    return outcomes[attempt.attempt_id] if attempt.attempt_id in outcomes else kernel.attempt(attempt.attempt_id).state


def _unavailable(*_):
    raise ConnectionError("gateway_transport_unavailable")


def _check_receipt(method, response, binding, native_id):
    if not isinstance(response, dict):
        raise ConnectionError("gateway_receipt_unverified")
    if method == "prompt.lookup_receipt":
        if "receipt" in response and response["receipt"] is None:
            return response
        receipt = response.get("receipt")
    else:
        receipt = response
    ref = receipt.get("ref") if isinstance(receipt, dict) else None
    if ref != {"profile_id": binding.authority, "session_id": binding.native_target}:
        if method == "prompt.lookup_receipt" and isinstance(ref, dict):
            raise Rejected("gateway_receipt_scope")
        raise ConnectionError("gateway_receipt_unverified")
    if native_id is not None and isinstance(receipt.get("admission_id"), str) and receipt["admission_id"] != native_id:
        raise Rejected("gateway_receipt_scope")
    return response


async def _operate(kernel, operation, attempt, binding, profile):
    discovery = discover_gateway_endpoint(profile)
    if discovery.reason_code == "profile_mismatch":
        raise Rejected("gateway_identity_mismatch")
    endpoint = discovery.endpoint
    if discovery.state != "ready" or endpoint is None:
        raise ConnectionError("gateway_transport_unavailable")
    if endpoint.profile_id != binding.authority:
        raise Rejected("gateway_identity_mismatch")

    loop = asyncio.get_running_loop()
    allowed_methods = {"prompt.submit"} if operation == "dispatch" else {"prompt.lookup_receipt", "prompt.receipt"}
    # GatewayClient needs the selected home for the native control ticket, not the profile's secrets.
    with bind_state(scope_for_profile(profile), secrets={}, terminal=False):
        async with connect_gateway(endpoint=endpoint) as client:
            epoch = await _identify(client, endpoint)
            if operation == "dispatch":
                await asyncio.to_thread(_require_local_route, endpoint, profile, binding)

            def rpc(method, params):
                if method not in allowed_methods:
                    raise Rejected("gateway_operation_scope")
                wire_method = method
                native_id = params.get("admission_id")
                if operation == "reconcile":
                    # The ordinary receipt verb can restore a cold Session before reading.
                    # Use the original immutable request identity even when the native ID is known.
                    wire_method = "prompt.lookup_receipt"
                    params = {"session_id": binding.native_target, "request_id": attempt.attempt_id,
                              "principal_id": binding.submission_principal, "input_digest": attempt.payload_hash,
                              "include_result": True}
                    request = _call(client, wire_method, **params)
                    wire_timeout = DEFAULT_RPC_TIMEOUT
                else:
                    request = _submit_bound(client, binding, epoch, params)
                    wire_timeout = 2 * DEFAULT_RPC_TIMEOUT
                future = asyncio.run_coroutine_threadsafe(request, loop)
                try:
                    response = future.result(timeout=wire_timeout + 5)
                except TimeoutError:
                    future.cancel()
                    raise
                verified = _check_receipt(wire_method, response, binding, native_id)
                return verified["receipt"] if method == "prompt.receipt" else verified

            return await asyncio.to_thread(_native_operation, kernel, operation, attempt, binding, rpc)


def run_operation(kernel, operation, *, attempt_id, profile_home, node):
    """Run one explicit local operation and return its status without exposing its receipt."""
    if operation not in {"dispatch", "reconcile"}:
        raise Rejected("invalid_gateway_operation")
    attempt = kernel.attempt(attempt_id)
    _require_ordinary(kernel, attempt.mission)
    binding = kernel.native_binding(attempt.mission, attempt.binding)
    profile = Path(profile_home).resolve(strict=True)
    if (binding is None or binding.harness != "hermes" or binding.node != node
            or binding.authority != str(profile) or binding.submission_principal != host_owner_subject()):
        raise Rejected("gateway_binding_mismatch")
    eligible = {"pending"} if operation == "dispatch" else {"claimed", "running", "unknown"}
    if attempt.state not in eligible:
        return attempt.state
    try:
        return asyncio.run(_operate(kernel, operation, attempt, binding, profile))
    except (DiscoveryError, GatewayClientError, OSError, WebSocketException) as error:
        if operation == "reconcile":
            return _native_operation(kernel, operation, attempt, binding, _unavailable)
        raise Rejected("gateway_transport_unavailable") from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--profile-home", type=Path, required=True)
    parser.add_argument("--node", required=True, help="Local deployment node recorded in the original binding")
    parser.add_argument("operation", choices=("dispatch", "reconcile"))
    parser.add_argument("attempt")
    args = parser.parse_args(argv)
    try:
        path = args.database.resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            _require_v6(db)
        outcome = run_operation(Kernel(path), args.operation, attempt_id=args.attempt,
                                profile_home=args.profile_home, node=args.node)
    except Rejected as error:
        parser.exit(2, error.code + "\n")
    except (OSError, sqlite3.Error):
        parser.exit(2, "gateway_operator_local_state_unavailable\n")
    print(json.dumps({"outcome": outcome}))


if __name__ == "__main__":
    main()
