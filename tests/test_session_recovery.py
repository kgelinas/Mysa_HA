"""Regression coverage for refresh tokens expiring outside the state poll."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.mysa.client import MysaClient


def session(exp, label):
    return SimpleNamespace(
        id_claims={"exp": exp},
        id_token=label,
        access_token=f"access-{label}",
        refresh_token=f"refresh-{label}",
        renew_access_token=AsyncMock(),
    )


@pytest.fixture
def thermostat():
    http = MagicMock()
    response = http.get.return_value.__aenter__.return_value
    response.status = 200
    response.raise_for_status = MagicMock()
    response.json = AsyncMock(return_value={"DeviceStatesObj": [{"Id": "upstairs"}]})
    with patch("custom_components.mysa.client.Store", return_value=AsyncMock()):
        client = MysaClient(MagicMock(), "test", "fake", http)
    client._user_id = "existing-id"
    client._user_obj = session(0, "expired")
    client._user_obj.renew_access_token.side_effect = Exception(
        "NotAuthorizedException: Refresh Token has expired"
    )
    return client


async def test_firmware_check_then_state_poll(thermostat):
    """Both firmware checks can run before the coordinator wakes up."""

    async def sign_in(*args):
        await asyncio.sleep(0)
        return session(9999999999, "new")

    with patch("custom_components.mysa.client.login", side_effect=sign_in) as login:
        await asyncio.gather(
            *(thermostat.fetch_firmware_info(d) for d in ("up", "down"))
        )
        assert "upstairs" in await thermostat.get_state()
    login.assert_awaited_once()
    assert thermostat.user_id == "existing-id"
    assert (
        thermostat._store.async_save.await_args.args[0]["refresh_token"]
        == "refresh-new"
    )
    assert all(
        call.kwargs["headers"].get("authorization") == "new"
        for call in thermostat.websession.get.call_args_list
    )


async def test_failed_login_is_bounded_and_recovers(thermostat):
    with patch("custom_components.mysa.client.login", new=AsyncMock()) as login:
        login.side_effect = [OSError("offline"), session(9999999999, "back")]
        with patch("custom_components.mysa.client.monotonic", return_value=1000):
            await thermostat.fetch_firmware_info("up")
            await thermostat.fetch_firmware_info("down")
            login.assert_awaited_once()
            thermostat.websession.get.assert_not_called()
        with patch("custom_components.mysa.client.monotonic", return_value=2000):
            assert "upstairs" in await thermostat.get_state()
        assert login.await_count == 2


async def test_transient_failure_keeps_refresh_token(thermostat):
    user = thermostat._user_obj
    user.renew_access_token.side_effect = TimeoutError()
    with patch("custom_components.mysa.client.login") as login:
        await thermostat.fetch_firmware_info("up")
        login.assert_not_called()
        thermostat.websession.get.assert_not_called()
        assert thermostat._user_obj is user


async def test_mqtt_and_http_share_one_new_session(thermostat):
    fresh = session(9999999999, "replacement")
    with (
        patch("custom_components.mysa.client.login", return_value=fresh) as login,
        patch(
            "custom_components.mysa.client.refresh_and_sign_url",
            return_value=("url", fresh),
        ) as sign,
    ):
        url, headers = await asyncio.gather(
            thermostat.get_signed_mqtt_url(), thermostat._get_auth_headers()
        )
    login.assert_awaited_once()
    sign.assert_awaited_once_with(fresh)
    assert url == "url"
    assert headers["authorization"] == "replacement"


async def test_routine_renewal_uses_no_password(thermostat):
    async def renew():
        await asyncio.sleep(0)
        thermostat._user_obj.id_claims = {"exp": 9999999999}
        thermostat._user_obj.id_token = "renewed"

    thermostat._user_obj.renew_access_token.side_effect = renew
    with patch("custom_components.mysa.client.login") as login:
        headers = await asyncio.gather(
            *(thermostat._get_auth_headers() for _ in range(4))
        )
    login.assert_not_called()
    thermostat._user_obj.renew_access_token.assert_awaited_once()
    assert all(h["authorization"] == "renewed" for h in headers)
