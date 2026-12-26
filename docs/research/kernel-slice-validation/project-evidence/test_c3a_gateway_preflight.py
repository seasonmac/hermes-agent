"""Contracts for a nonmutating C3a installed Gateway preflight."""

from datetime import UTC, datetime
import json

import pytest

from c3a_gateway_preflight import PreflightRefused, observe


CODE_SHA = "1" * 40


@pytest.fixture
def owner(tmp_path, monkeypatch):
    profile = tmp_path.resolve()
    identity = {
        "kind": "hermes-gateway", "pid": 123, "start_time": 123456, "hermes_home": str(profile),
        "state": "ready", "runtime_protocol": 1, "instance_id": "instance-1", "authority_epoch": 2,
        "served_profiles": [{"home": str(profile), "profile_id": str(profile)}],
        "capabilities": ["session-authority-v1"], "code_sha": CODE_SHA, "code_version": "0.23.1",
    }
    status = {
        **{key: identity[key] for key in ("kind", "pid", "start_time", "hermes_home", "code_sha", "code_version")},
        "answering_pid": 123, "gateway_state": "running", "restart_requested": False, "platforms": {},
        "updated_at": datetime.now(UTC).isoformat(),
    }
    answers = [identity, status, identity.copy()]
    verbs = []

    def query(home, raw):
        assert home == profile
        request = json.loads(raw)
        assert request == {"verb": ("identify", "status", "identify")[len(verbs)], "protocol": 1, "id": 1}
        verbs.append(request["verb"])
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps({"protocol": 1, "id": 1, "ok": True, "result": answer}).encode()

    monkeypatch.setattr("c3a_gateway_preflight.private_control_query", query)
    return profile, answers, verbs


def test_same_installed_ordinary_owner_reports_control_scope_only(owner):
    profile, answers, verbs = owner
    updated = answers[1]["updated_at"]

    assert observe(profile, expected_code_sha=CODE_SHA) == {
        "schema": "hermes-c3a-gateway-preflight-v1", "profile_home": str(profile), "pid": 123,
        "start_time": 123456, "instance_id": "instance-1", "authority_epoch": 2,
        "code_sha": CODE_SHA, "code_version": "0.23.1", "status_updated_at": updated,
        "control_scope_verified": True,
        "lookup_capability_verified": False, "ordinary_mission_recovery_verified": False,
    }
    assert verbs == ["identify", "status", "identify"]


@pytest.mark.parametrize(("index", "key", "value", "reason"), [
    (0, "code_sha", "2" * 40, "gateway_code_mismatch"),
    (0, "served_profiles", [{"home": "/other", "profile_id": "/other"}], "gateway_profile_scope"),
    (0, "parked_profiles", {"other": {}}, "gateway_profile_scope"),
    (0, "state", "draining", "gateway_runtime_not_ready"),
    (1, "answering_pid", 456, "gateway_instance_changed"),
    (1, "start_time", 123457, "gateway_instance_changed"),
    (1, "code_sha", "2" * 40, "gateway_code_mismatch"),
    (1, "updated_at", "2020-01-01T00:00:00+00:00", "gateway_runtime_not_ready"),
    (1, "platforms", {"feishu": {"connected": True}}, "gateway_profile_scope"),
    (1, "platforms", None, "gateway_profile_scope"),
    (2, "instance_id", "replacement", "gateway_instance_changed"),
    (2, "authority_epoch", 3, "gateway_instance_changed"),
])
def test_refuses_stale_mixed_or_drifting_control_state(owner, index, key, value, reason):
    profile, answers, _ = owner
    answers[index][key] = value

    with pytest.raises(PreflightRefused, match=f"^{reason}$"):
        observe(profile, expected_code_sha=CODE_SHA)


def test_refuses_missing_live_owner_without_lock_repair(tmp_path):
    lock = tmp_path / "gateway.lock"
    lock.touch()
    lock.chmod(0o644)

    with pytest.raises(PreflightRefused, match="^gateway_control_unavailable$"):
        observe(tmp_path, expected_code_sha=CODE_SHA)

    assert lock.stat().st_mode & 0o777 == 0o644


def test_requires_full_expected_source_hash_before_control_io(owner):
    profile, _, verbs = owner

    with pytest.raises(PreflightRefused, match="^invalid_expected_code_sha$"):
        observe(profile, expected_code_sha=CODE_SHA[:12])

    assert verbs == []
