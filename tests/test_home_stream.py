"""Tests for the home stream heartbeat (mirrors the official app's refresh)."""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.mysa.client import (
    STREAM_REFRESH_INTERVAL_S,
    STREAM_TIMEOUT_S,
    MysaClient,
)


def _resp(status=200):
    resp = MagicMock()
    resp.status = status
    resp.reason = "err"
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


@pytest.fixture
def client():
    hass = MagicMock()
    with patch("custom_components.mysa.client.Store"):
        c = MysaClient(hass, "user", "pass")
    c._user_obj = MagicMock()
    c._user_obj.id_claims = {"exp": time.time() + 3600}
    c._user_obj.id_token = "tok"
    c.websession = MagicMock()
    c.homes = [{"Id": "home1"}, {"Id": "home2"}]
    return c


async def test_request_home_stream_posts_expected_request(client):
    client.websession.post.return_value = _resp(200)
    assert await client.request_home_stream("home1") is True
    args, kwargs = client.websession.post.call_args
    assert args[0].endswith("/mysa-legacy/stream/home/home1")
    assert kwargs["json"] == {"timeout": STREAM_TIMEOUT_S}
    assert "headers" in kwargs


async def test_request_home_stream_no_session_returns_false(client):
    client._user_obj = None
    assert await client.request_home_stream("home1") is False
    client.websession.post.assert_not_called()


async def test_request_home_stream_http_error_is_non_fatal(client):
    client.websession.post.return_value = _resp(500)
    assert await client.request_home_stream("home1") is False


async def test_request_home_stream_exception_is_non_fatal(client):
    client.websession.post.side_effect = RuntimeError("boom")
    assert await client.request_home_stream("home1") is False
    assert client._stream_failure_logged is True
    client.websession.post.side_effect = None
    client.websession.post.return_value = _resp(200)
    assert await client.request_home_stream("home1") is True
    assert client._stream_failure_logged is False


async def test_refresh_home_streams_rate_limited(client):
    client.websession.post.return_value = _resp(200)
    await client.refresh_home_streams()
    assert client.websession.post.call_count == 2

    await client.refresh_home_streams()  # not due yet
    assert client.websession.post.call_count == 2

    for h in client._last_stream_request:
        client._last_stream_request[h] -= STREAM_REFRESH_INTERVAL_S + 1
    await client.refresh_home_streams()
    assert client.websession.post.call_count == 4


async def test_refresh_home_streams_force_and_failure_not_recorded(client):
    client.websession.post.return_value = _resp(500)
    await client.refresh_home_streams()
    assert client._last_stream_request == {}
    await client.refresh_home_streams()  # retried since nothing recorded
    assert client.websession.post.call_count == 4

    client.websession.post.return_value = _resp(200)
    await client.refresh_home_streams()
    await client.refresh_home_streams(force=True)
    assert client.websession.post.call_count == 8


async def test_refresh_home_streams_no_homes(client):
    client.homes = []
    await client.refresh_home_streams()
    client.websession.post.assert_not_called()


async def test_get_state_sends_heartbeat_and_survives_failure(client):
    """get_state must trigger the heartbeat but not fail if it fails."""
    client.fetch_homes = AsyncMock(return_value=client.homes)

    def ctx(payload):
        r = MagicMock()
        r.raise_for_status = MagicMock()
        r.json = AsyncMock(return_value=payload)
        r.__aenter__ = AsyncMock(return_value=r)
        r.__aexit__ = AsyncMock(return_value=False)
        return r

    responses = [
        ctx({"DeviceStatesObj": [{"Id": "d1", "CorrectedTemp": 20}]}),
        ctx({"DevicesObj": [{"Id": "d1"}]}),
    ]
    client.websession.get = MagicMock(side_effect=responses)
    client.websession.post = MagicMock(side_effect=RuntimeError("down"))

    with patch.object(
        client, "refresh_home_streams", wraps=client.refresh_home_streams
    ) as spy:
        states = await client.get_state()

    spy.assert_awaited_once()
    assert "d1" in states
