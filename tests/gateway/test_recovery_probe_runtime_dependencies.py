"""The standalone recovery diagnostics run with runtime dependencies alone."""

from pathlib import Path
from shutil import copytree
import subprocess
import sys

import pytest
import websockets

from hermes_cli.gateway_runtime_discovery import DiscoveryError
from tests.gateway.fixtures import local_recovery_probe


def test_recovery_probe_imports_without_pytest(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    integration = repo / 'docs/research/kernel-slice-validation/integration'
    installed = Path(websockets.__file__).resolve().parent
    # Suppress all site-packages and let the child find only the probe's runtime dependency.
    view = tmp_path / 'packages'
    copytree(installed, view / 'websockets')
    program = """
from importlib.util import find_spec
from pathlib import Path
import sys

sys.path[:0] = sys.argv[1:4]
assert find_spec('pytest') is None
from tests.gateway.fixtures.local_recovery_probe import daemon
from hermes_kernel import connect

home = Path(sys.argv[4])
try:
    connect(home, {'instance_id': 'fixture', 'api_origin': 'http://127.0.0.1:1'})
except (OSError, ValueError):
    pass  # There is no owner for this unserved home.
else:
    raise AssertionError('the probe obtained a ticket for an unserved home')
"""
    result = subprocess.run(
        [sys.executable, '-I', '-S', '-B', '-c', program, str(repo), str(integration),
         str(view), str(tmp_path)],
        text=True, capture_output=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('refusal', [
    b'{"protocol":1,"id":1,"ok":false,"error":"identify rejected"}\n',
    b'{"protocol":1,"id":2,"ok":true,"result":{"state":"ready"}}\n',
    b'{"protocol":1,"id":1,"ok":true,"result":{"state":"conflict"}}\n',
])
def test_recovery_boot_retries_missing_owner_but_fails_on_definitive_reply(tmp_path, monkeypatch, refusal):
    fixture = tmp_path / 'tests/gateway/fixtures/idle.py'
    fixture.parent.mkdir(parents=True)
    fixture.write_text('from threading import Event\nEvent().wait(30)\n')
    responses = [
        FileNotFoundError('control socket not yet created'),
        TimeoutError('control transport busy'),
        b'{"protocol":1,"id":1,"ok":true,"result":{"state":"starting"}}\n',
        refusal,
    ]

    def read_control(*args, **kwargs):
        assert responses, 'the probe retried after receiving a definitive control reply'
        response = responses.pop(0)
        if isinstance(response, OSError):
            raise response
        return response

    monkeypatch.setattr(local_recovery_probe, 'private_control_query', read_control)
    with pytest.raises(DiscoveryError, match='invalid_control_response'):
        with local_recovery_probe.daemon(tmp_path, tmp_path, local_recovery_probe.child_env(),
                                         barrier=True, fixture=fixture.name):
            pytest.fail('the rejected owner must not be ready')
    assert not responses
