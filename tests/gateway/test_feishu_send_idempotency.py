"""Feishu outbound retries preserve the platform request's deduplication key."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.feishu import adapter as feishu


@pytest.fixture
def outbound(monkeypatch):
    adapter = feishu.FeishuAdapter(PlatformConfig())
    endpoint = SimpleNamespace(create=Mock(), reply=Mock())
    adapter._client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=endpoint)))

    async def run_blocking(call, *args):
        return call(*args)

    monkeypatch.setattr(adapter, "_run_blocking", run_blocking)
    monkeypatch.setattr(feishu.asyncio, "sleep", AsyncMock())
    return adapter, endpoint


def _accepted(message_id):
    return SimpleNamespace(success=lambda: True, data=SimpleNamespace(message_id=message_id))


def _request_uuids(endpoint):
    return [call.args[0].request_body.uuid for call in endpoint.call_args_list]


@pytest.mark.asyncio
async def test_create_retry_reuses_uuid_for_only_its_logical_send(outbound):
    adapter, endpoint = outbound
    endpoint.create.side_effect = [TimeoutError(), _accepted("om_first"), _accepted("om_second")]

    first = await adapter.send("oc_test", "same text")
    second = await adapter.send("oc_test", "same text")

    assert first.success and first.message_id == "om_first"
    assert second.success and second.message_id == "om_second"
    initial, retry, next_send = _request_uuids(endpoint.create)
    assert initial and initial == retry
    assert next_send and next_send != initial


@pytest.mark.asyncio
async def test_reply_fallback_create_retries_with_its_own_uuid(outbound):
    adapter, endpoint = outbound
    endpoint.reply.side_effect = [TimeoutError(), SimpleNamespace(success=lambda: False, code=230011)]
    endpoint.create.side_effect = [TimeoutError(), _accepted("om_fallback")]

    result = await adapter.send("oc_test", "reply text", reply_to="om_withdrawn")

    assert result.success and result.message_id == "om_fallback"
    reply, reply_retry = _request_uuids(endpoint.reply)
    create, create_retry = _request_uuids(endpoint.create)
    assert reply and reply == reply_retry
    assert create and create == create_retry
    assert create != reply
