"""Verify frozen remote readback on an isolated transport."""

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest


def _expected():
    paths = {
        "public": {"path": "/owner/public.py", "sha256": "1" * 64},
        "prospective": {"path": "/owner/prospective.py", "sha256": "2" * 64},
        "closed": {"path": "/owner/closed.py", "sha256": "3" * 64},
    }
    return {
        "node": "ubuntu", "release": "4" * 64, "ssh": "season@100.121.114.19",
        "hostname": "frozen-ubuntu", "python": "/owner/python", "repo": "/owner/hermes",
        "roster_sha256": "5" * 64, "allowed_self_open_id_sha256": ["6" * 64],
        "worker_files": paths, "sender": None, "models": None,
    }


def _output(expected):
    return {
        "node": "ubuntu", "hostname": expected["hostname"], "roster_matches": True,
        "worker_files": expected["worker_files"],
        "provider": "alibaba-cn", "model": "glm-5.2", "feishu": "connected",
        "journal_pending": {"accepted_work_pending": 0, "terminal_results_unregistered": 0, "outbox_unrecorded": 0},
        "gateway": {"pid": 42, "invocation_sha256": "7" * 64, "plugin_sha256": "8" * 64},
    }


def test_strict_readonly_transport_reports_absent_candidate():
    from field_ubuntu_readback import read_ubuntu

    expected = _expected()
    reply = _output(expected)
    reply["worker_files"] = dict(reply["worker_files"], prospective={
        "path": expected["worker_files"]["prospective"]["path"], "sha256": None,
    })
    calls = []

    def run(argv, *, input, capture_output, timeout, check):
        calls.append(argv)
        assert "-T" in argv and "StrictHostKeyChecking=yes" in argv
        assert "ForwardAgent=no" in argv and argv[-2] == expected["ssh"]
        assert json.loads(input) == expected and capture_output and not check
        assert "dotenv" not in argv[-1] and "project-prepared" not in argv[-1]
        return CompletedProcess(argv, 0, json.dumps(reply).encode())

    result = read_ubuntu(expected, run=run)
    assert len(calls) == 1 and result["authenticated"]
    assert result["worker_files"]["prospective"]["sha256"] is None


@pytest.mark.parametrize("wrong", ["destination", "host", "worker", "json", "roster", "unexpected-sender"])
def test_bad_route_or_unbound_worker_cannot_be_settled(wrong):
    from field_ubuntu_readback import read_ubuntu

    expected = _expected()
    if wrong == "destination":
        expected["ssh"] = "unapproved@fixture.invalid"
    reply = _output(expected)
    if wrong == "host":
        reply["hostname"] = "other"
    if wrong == "worker":
        reply["worker_files"] = dict(reply["worker_files"], prospective={
            "path": expected["worker_files"]["prospective"]["path"], "sha256": "9" * 64,
        })
    if wrong == "roster":
        reply["roster_matches"] = False
    if wrong == "unexpected-sender":
        reply["ubuntu_sender"] = {"node": "unbound", "authenticated": True}
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return CompletedProcess(args, 0, b"garbage" if wrong == "json" else json.dumps(reply).encode())

    with pytest.raises(ValueError):
        read_ubuntu(expected, run=run)
    assert len(calls) == int(wrong != "destination")


@pytest.mark.parametrize("alter", [None, "absent-worker", "writer-pid"])
def test_native_sender_readback_requires_installed_worker_and_bound_pid(alter):
    from field_ubuntu_readback import read_ubuntu

    expected = _expected()
    cli = {"plugin_path": "/owner/plugin/__init__.py", "plugin_sha256": "8" * 64,
           "journal_directory": "/owner/plugin"}
    active = {"pid": 42, "invocation_sha256": "7" * 64}
    previous = {"pid": 41, "invocation_sha256": "6" * 64}
    expected["sender"] = {
        "service": "hermes-gateway.service", "node": "ubuntu",
        "cli": cli, "active_process": active, "previous_process": previous,
    }
    reply = _output(expected)
    reply["ubuntu_sender"] = {
        "authenticated": True, "node": "ubuntu", "service": expected["sender"]["service"],
        "cli": cli, "active_writers": [dict(cli, process=active)], "retired_process": previous,
        "feishu": {"state": "connected", "heartbeat_current": True, "writer_pid": 42},
    }
    if alter == "absent-worker":
        reply["worker_files"] = dict(reply["worker_files"], prospective={
            "path": expected["worker_files"]["prospective"]["path"], "sha256": None,
        })
    elif alter == "writer-pid":
        reply["ubuntu_sender"]["feishu"]["writer_pid"] = 41

    def run(*args, **kwargs):
        return CompletedProcess(args, 0, json.dumps(reply).encode())

    if alter:
        with pytest.raises(ValueError, match="scoped readback"):
            read_ubuntu(expected, run=run)
    else:
        result = read_ubuntu(expected, run=run)
        assert result["ubuntu_sender"]["checked_at_utc"] == result["checked_at_utc"]


def test_permission_failure_is_not_candidate_absence(monkeypatch):
    from field_ubuntu_readback import _REMOTE

    namespace = {"__name__": "isolated_ubuntu_reader"}
    exec(compile(_REMOTE, "<frozen-ubuntu-readback>", "exec"), namespace)

    def unreadable(self):
        raise PermissionError("fixture ACL denied lstat")

    monkeypatch.setattr(Path, "lstat", unreadable)
    wanted = {"prospective": _expected()["worker_files"]["prospective"]}
    with pytest.raises(PermissionError):
        namespace["worker_pins"](wanted)
