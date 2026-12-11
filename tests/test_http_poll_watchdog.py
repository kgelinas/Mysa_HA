"""Tests for the HTTP poll watchdog that survives MQTT timer resets."""

import time
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState

from custom_components.mysa import (
    HTTP_POLL_INTERVAL,
    HTTP_POLL_INTERVAL_FAST,
    HTTP_POLL_WATCHDOG,
    _poll_interval_for,
    async_setup_entry,
)


@pytest.fixture
def mock_entry():
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {"username": "u", "password": "p"}
    entry.options = {}
    entry.add_update_listener = MagicMock(return_value=MagicMock())
    entry.async_on_unload = MagicMock()
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    return entry


async def _setup(hass, mock_entry, devices=None):
    with (
        patch("custom_components.mysa.MysaApi") as MockApi,
        patch("custom_components.mysa.DataUpdateCoordinator") as MockCoordinator,
        patch("custom_components.mysa.ir.async_delete_issue"),
        patch("custom_components.mysa.async_track_time_interval") as mock_track,
    ):
        api = AsyncMock()
        api.last_http_refresh = 0.0
        api.devices = devices
        MockApi.return_value = api
        coordinator = MagicMock()
        coordinator.async_config_entry_first_refresh = AsyncMock()
        coordinator.async_request_refresh = AsyncMock()
        MockCoordinator.return_value = coordinator
        hass.config_entries = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()

        assert await async_setup_entry(hass, mock_entry) is True
    return api, coordinator, mock_track


@pytest.mark.asyncio
async def test_watchdog_registered_and_unloaded(hass, mock_entry):
    _, _, mock_track = await _setup(hass, mock_entry)
    mock_track.assert_called_once()
    assert mock_track.call_args.args[2] == HTTP_POLL_WATCHDOG
    assert HTTP_POLL_WATCHDOG < HTTP_POLL_INTERVAL
    mock_entry.async_on_unload.assert_any_call(mock_track.return_value)


@pytest.mark.asyncio
async def test_watchdog_refreshes_only_when_overdue(hass, mock_entry):
    api, coordinator, mock_track = await _setup(hass, mock_entry)
    watchdog = mock_track.call_args.args[1]

    api.last_http_refresh = time.time()  # just polled
    await watchdog(None)
    coordinator.async_request_refresh.assert_not_awaited()

    api.last_http_refresh = time.time() - HTTP_POLL_INTERVAL.total_seconds() - 1
    await watchdog(None)
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_tick_sends_heartbeat_every_time_even_when_poll_not_due(hass, mock_entry):
    """The heartbeat must not depend on the HTTP poll being due."""
    api, coordinator, mock_track = await _setup(hass, mock_entry)
    tick = mock_track.call_args.args[1]

    api.last_http_refresh = time.time()  # poll not due
    await tick(None)
    await tick(None)
    assert api.client.refresh_home_streams.await_count == 2
    coordinator.async_request_refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_lite_device_gets_fast_interval(hass, mock_entry):
    devices = {"a": {"Model": "BB-V2-0"}, "b": {"Model": "BB-V2-0-L"}}
    api, coordinator, mock_track = await _setup(hass, mock_entry, devices)
    assert coordinator.update_interval == HTTP_POLL_INTERVAL_FAST

    tick = mock_track.call_args.args[1]
    api.last_http_refresh = time.time() - HTTP_POLL_INTERVAL_FAST.total_seconds() - 1
    await tick(None)
    coordinator.async_request_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_lite_keeps_default_interval(hass, mock_entry):
    devices = {"a": {"Model": "BB-V2-0"}, "b": {"Model": "AC-V1-0"}}
    api, coordinator, mock_track = await _setup(hass, mock_entry, devices)
    assert coordinator.update_interval == HTTP_POLL_INTERVAL

    tick = mock_track.call_args.args[1]
    api.last_http_refresh = time.time() - HTTP_POLL_INTERVAL_FAST.total_seconds() - 1
    await tick(None)  # 61s old: not overdue for a 120s interval
    coordinator.async_request_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    "devices,expected",
    [
        (None, HTTP_POLL_INTERVAL),
        ({}, HTTP_POLL_INTERVAL),
        ({"a": {"Model": "BB-V2-0"}}, HTTP_POLL_INTERVAL),
        ({"a": {"Model": "ST-V1-0"}}, HTTP_POLL_INTERVAL),
        ({"a": {"Model": "BB-V2-0-L"}}, HTTP_POLL_INTERVAL_FAST),
        ({"a": {"Model": "BB-V1-1-Lite"}}, HTTP_POLL_INTERVAL_FAST),
        ({"a": "garbage"}, HTTP_POLL_INTERVAL),
    ],
)
def test_poll_interval_for(devices, expected):
    assert _poll_interval_for(devices) == expected


@pytest.mark.asyncio
async def test_get_state_records_last_http_refresh():
    from custom_components.mysa.mysa_api import MysaApi

    hass = MagicMock()
    with patch("custom_components.mysa.mysa_api.MysaClient"):
        api = MysaApi("u", "p", hass)
    api.client.get_state = AsyncMock(return_value={})
    before = time.time()
    await api.get_state()
    assert api.last_http_refresh >= before
