"""Exercise a neutral request, reply and planner continuation through two Hermes workers.

The caller owns the authenticated transports and pins the hostname and worker source.
Each invocation of run_node(role, attempt, *, query_only) uses the same host-local
receipt directory. A query must return a previously committed receipt or fail
without executing a turn. Use one controller at a time. Put the collaboration-runtime
src directory on PYTHONPATH.
"""

import re

from collab_runtime.kernel import Kernel
from collab_runtime.mission import MissionEntry
from collab_runtime.native_results import goal_result
from collab_runtime.observations import observations
from collab_runtime.store import digest


class ProbeError(RuntimeError):
    pass


def require(condition, description):
    if not condition:
        raise ProbeError(description)


def observe_worker(run_node, role, attempt, source_sha256, hostname, *, query_only):
    require(
        digest(attempt.payload) == attempt.payload_hash, "attempt input hash mismatch"
    )
    packet = run_node(role, attempt, query_only=query_only)
    expected = {
        "role": role,
        "attempt": attempt.attempt_id,
        "binding": attempt.binding,
        "payload_hash": attempt.payload_hash,
        "source_sha256": source_sha256,
        "hostname": hostname,
    }
    require(isinstance(packet, dict), "worker receipt must be an object")
    for key, value in expected.items():
        require(packet.get(key) == value, f"{role} worker receipt disagrees on {key}")
    require(
        type(packet.get("receipt_replay")) is bool, "missing worker receipt replay flag"
    )
    require(
        isinstance(packet.get("native_id"), str) and packet["native_id"],
        "missing native turn",
    )
    require(
        isinstance(packet.get("session_id"), str) and packet["session_id"],
        "missing native session",
    )
    if query_only:
        require(packet["receipt_replay"], "worker did not return a stored receipt")
    return packet


def execute(
    database, kernel, attempt, role, run_node, source_sha256, hostname, replay_peer
):
    fresh_claim = attempt.state == "pending"
    if fresh_claim:
        attempt = kernel.claim(attempt.attempt_id, expected_native_binding=None)
        require(attempt is not None, "could not claim admitted attempt")
    require(
        attempt.state in {"claimed", "running", "unknown", "completed"},
        "unexpected attempt state",
    )
    try:
        packet = observe_worker(
            run_node, role, attempt, source_sha256, hostname, query_only=not fresh_claim
        )
        if role == "peer" and fresh_claim and replay_peer:
            # Lose the first return after the worker commits, before the kernel records acceptance.
            # Retain only a checksum for comparing the recovered response.
            checksum = digest(
                {k: v for k, v in packet.items() if k != "receipt_replay"}
            )
            del packet
            kernel.unknown(attempt.attempt_id)
            kernel = Kernel(database)
            current = kernel.attempt(attempt.attempt_id)
            require(
                current.state == "unknown" and current.native_id is None,
                "peer acceptance was not lost",
            )
            packet = observe_worker(
                run_node, role, current, source_sha256, hostname, query_only=True
            )
            require(
                checksum
                == digest({k: v for k, v in packet.items() if k != "receipt_replay"}),
                "recovered peer receipt differs from the original",
            )
    except Exception:
        kernel.unknown(attempt.attempt_id)
        raise
    return packet


def checked_action(role, packet, attempt, nonce):
    action = goal_result(packet, "hermes")
    # Validate the neutral challenge before passing the original native fields into the kernel.
    if role == "lead":
        require(
            not attempt.payload["messages"],
            "first planner received unexpected messages",
        )
        expected = dict(
            action="request",
            message_id="ask-" + nonce,
            request_id="req-" + nonce,
            recipient="peer",
            body="REQUEST " + nonce,
        )
    else:
        messages = attempt.payload["messages"]
        require(len(messages) == 1, f"{role} requires exactly one frozen message")
        message = messages[0]
        if role == "peer":
            require(
                message["kind"] == "request" and message["body"] == "REQUEST " + nonce,
                "unexpected frozen peer input",
            )
            expected = dict(
                action="reply",
                message_id="answer-" + nonce,
                reply_to=message["message_id"],
                response_status="answered",
                body="REPLY " + nonce,
            )
        else:
            require(
                message["kind"] == "reply" and message["body"] == "REPLY " + nonce,
                "unexpected frozen continuation input",
            )
            expected = dict(
                action="complete",
                reply_id=message["message_id"],
                body="COMPLETE " + nonce,
            )
    require(action == expected, f"unexpected native {role} action")
    return action


def record_message(kernel, database, attempt, action):
    if action["action"] == "request":
        method = "request"
        arguments = [
            action[key] for key in ("message_id", "request_id", "recipient", "body")
        ]
    else:
        method = "reply"
        arguments = [
            action[key] for key in ("message_id", "reply_to", "response_status", "body")
        ]
    receipt = getattr(kernel, method)(attempt.attempt_id, *arguments)
    duplicate = getattr(Kernel(database), method)(attempt.attempt_id, *arguments)
    require(
        receipt == duplicate and receipt["in_reply_to"] == action["message_id"],
        f"duplicate {method} delivery did not return the original receipt",
    )
    return receipt


def exercise(
    database,
    run_node,
    *,
    source_sha256,
    hosts,
    nonce,
    mission="neutral-roundtrip",
    replay_peer=True,
):
    """Run or recover a single mission, returning independently queryable ledger evidence.

    With replay_peer=False workers may be one-shot. Completed or interrupted missions
    then require their original host-local receipts to recover.
    """
    require(
        re.fullmatch(r"[0-9a-f]{64}", source_sha256), "expected SHA-256 of worker bytes"
    )
    require(re.fullmatch(r"[0-9a-f]{1,64}", nonce), "expected a hexadecimal challenge")
    require(
        all(isinstance(hosts.get(key), str) and hosts[key] for key in ("lead", "peer")),
        "pin both worker hostnames",
    )
    kernel = Kernel(database)
    goal = "Exchange one neutral marker with peer. Nonce " + nonce
    # The slot pins the worker program and host. Hermes assigns its own turn and
    # session IDs inside the worker after the kernel claim.
    lead_binding = dict(
        id=f"{mission}:lead:{source_sha256}",
        harness="hermes",
        node=hosts["lead"],
        reserve=1,
    )
    first = MissionEntry(kernel).start(
        mission,
        "neutral-exchange",
        ["lead", "peer"],
        3,
        goal=goal,
        lead="lead",
        binding=lead_binding,
    )
    peer_binding = f"{mission}:peer:{source_sha256}"
    kernel.bind(mission, peer_binding, "peer", "hermes", hosts["peer"])
    turns = {}
    attempt = first
    for role in ("lead", "peer", "resume"):
        hostname = hosts["peer" if role == "peer" else "lead"]
        packet = execute(
            database,
            kernel,
            attempt,
            role,
            run_node,
            source_sha256,
            hostname,
            replay_peer,
        )
        action = checked_action(role, packet, attempt, nonce)
        kernel.accept(attempt.attempt_id, packet["native_id"], active_evidence=False)
        turns[role] = {
            key: packet[key]
            for key in (
                "attempt",
                "binding",
                "payload_hash",
                "hostname",
                "source_sha256",
                "native_id",
                "session_id",
                "receipt_replay",
                "native_entry",
                "model_mode",
                "provider_requests",
            )
            if key in packet
        }
        turns[role]["native_action"] = action
        if role == "resume":
            kernel.finish(
                attempt.attempt_id,
                packet["native_id"],
                "completed",
                result={"final_response": packet["final_response"]},
            )
            break
        receipt = record_message(kernel, database, attempt, action)
        kernel = Kernel(database)
        if role == "lead":
            kernel.finish(
                attempt.attempt_id,
                packet["native_id"],
                "completed",
                wait_for=receipt["in_reply_to"],
            )
            exchange = observations(kernel, mission)["requests"][0]
            if not exchange["response_id"]:
                require(
                    exchange["wait_status"] == "unresolved"
                    and exchange["sender_step_state"] == "waiting_event",
                    "request did not establish a planner wait",
                )
            step = receipt["recipient_step"]["step_id"]
            peer_id = mission + ":peer-turn"
            if any(row["id"] == peer_id for row in kernel.status(mission)["attempts"]):
                attempt = kernel.attempt(peer_id)
                require(
                    (attempt.step, attempt.binding) == (step, peer_binding),
                    "unexpected existing peer attempt",
                )
            else:
                attempt = kernel.admit(
                    mission, step, peer_id, peer_binding, {}, reserve=1
                )
        else:
            kernel.finish(
                attempt.attempt_id,
                packet["native_id"],
                "completed",
                result={"final_response": packet["final_response"]},
            )
            attempt = MissionEntry(kernel).continue_planning(
                mission, previous_attempt_id=first.attempt_id
            )
            kernel = Kernel(database)
            duplicate = MissionEntry(kernel).continue_planning(
                mission, previous_attempt_id=first.attempt_id
            )
            require(attempt == duplicate, "repeated continuation created another turn")

    kernel = Kernel(database)
    status = kernel.status(mission)
    rows = status["attempts"]
    require(
        len(rows) == 3 and all(row["state"] == "completed" for row in rows),
        "unexpected final attempts",
    )
    exchanges = observations(kernel, mission)["requests"]
    require(
        len(exchanges) == 1 and len(exchanges[0]["replies"]) == 1,
        "unexpected number of messages",
    )
    request = exchanges[0]
    reply = request["replies"][0]
    require(
        request["wait_status"] == "response_recorded"
        and request["response_id"] == reply["message"]["message_id"]
        and request["consumed_by_attempt"]
        == reply["source_attempt"]
        == turns["peer"]["attempt"]
        and reply["consumed_by_attempt"] == turns["resume"]["attempt"]
        and request["source_attempt"] == first.attempt_id
        and request["receipt"]["message_id"] != reply["receipt"]["message_id"],
        "request or reply lost its provenance",
    )
    events = kernel.events(mission)
    require(
        [event["event"] for event in events].count("runtime_recorded") == 2,
        "duplicate message persisted",
    )
    require(
        [event["event"] for event in events].count("planning_continued") == 1,
        "duplicate planner continuation",
    )
    return {
        "mission": mission,
        "turns": turns,
        "observations": {"mission": mission, "requests": exchanges},
        "completed_attempts": len(rows),
        "kernel_fixture_units": {
            key: status[key] for key in ("budget", "used", "reserved")
        },
        "duplicate_deliveries_returned_original_receipts": True,
        "planning_continuations": 1,
        "peer_return_recovered_from_worker_receipt": turns["peer"]["receipt_replay"]
        and any(
            event["event"] == "acceptance_unknown"
            and event["subject"] == turns["peer"]["attempt"]
            for event in events
        ),
    }
