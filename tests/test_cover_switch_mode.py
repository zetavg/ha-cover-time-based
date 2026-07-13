"""Tests for SwitchModeCover._send_open/close/stop.

Each test verifies the exact sequence of homeassistant.turn_on/turn_off
service calls for the latching relay (switch) mode.

By default the calls are fire-and-forget (blocking=False), matching every
other mode. See TestSwitchModeBlockingCalls below for the wait_for_confirmation
option, which makes them block instead: for relays that confirm state
asynchronously (e.g. a SwitchBot Bot over BLE, with multi-second connection
delays), the caller in cover_base.py starts the travel timer immediately
after these calls return. A non-blocking call returns before the relay
actually confirms on/off, so the timer would start counting before the motor
has actually started moving — decoupling tracked position from reality.
Wired/Zigbee relays are unaffected either way since their service calls
already complete in milliseconds.
"""

import asyncio

import pytest
from unittest.mock import AsyncMock, MagicMock, call, patch

from custom_components.cover_time_based.cover import (
    CONTROL_MODE_PULSE,
    CONTROL_MODE_TOGGLE,
)
from custom_components.cover_time_based.cover_switch_mode import SwitchModeCover


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def _make_switch_cover(
    open_switch="switch.open",
    close_switch="switch.close",
    stop_switch=None,
    tilt_open_switch=None,
    tilt_close_switch=None,
    tilt_stop_switch=None,
    wait_for_confirmation=False,
):
    """Create a SwitchModeCover wired to a mock hass."""
    cover = SwitchModeCover(
        device_id="test_switch",
        name="Test Switch",
        tilt_strategy=None,
        travel_time_close=30,
        travel_time_open=30,
        tilt_time_close=None,
        tilt_time_open=None,
        travel_startup_delay=None,
        tilt_startup_delay=None,
        endpoint_runon_time=None,
        min_movement_time=None,
        open_switch_entity_id=open_switch,
        close_switch_entity_id=close_switch,
        stop_switch_entity_id=stop_switch,
        tilt_open_switch=tilt_open_switch,
        tilt_close_switch=tilt_close_switch,
        tilt_stop_switch=tilt_stop_switch,
        wait_for_confirmation=wait_for_confirmation,
    )
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.async_create_task = lambda coro: asyncio.ensure_future(coro)
    cover.hass = hass
    return cover


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _calls(mock: AsyncMock):
    return mock.call_args_list


def _ha(service, entity_id, blocking=False):
    return call("homeassistant", service, {"entity_id": entity_id}, blocking)


# ---------------------------------------------------------------------------
# _send_open
# ---------------------------------------------------------------------------


class TestSwitchModeSendOpen:
    @pytest.mark.asyncio
    async def test_open_without_stop_switch(self):
        cover = _make_switch_cover()
        await cover._send_open()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_on", "switch.open"),
        ]

    @pytest.mark.asyncio
    async def test_open_with_stop_switch(self):
        """Stop switch is not valid in switch mode; it must be ignored."""
        cover = _make_switch_cover(stop_switch="switch.stop")
        await cover._send_open()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_on", "switch.open"),
        ]


# ---------------------------------------------------------------------------
# _send_close
# ---------------------------------------------------------------------------


class TestSwitchModeSendClose:
    @pytest.mark.asyncio
    async def test_close_without_stop_switch(self):
        cover = _make_switch_cover()
        await cover._send_close()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.open"),
            _ha("turn_on", "switch.close"),
        ]

    @pytest.mark.asyncio
    async def test_close_with_stop_switch(self):
        """Stop switch is not valid in switch mode; it must be ignored."""
        cover = _make_switch_cover(stop_switch="switch.stop")
        await cover._send_close()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.open"),
            _ha("turn_on", "switch.close"),
        ]


# ---------------------------------------------------------------------------
# _send_stop
# ---------------------------------------------------------------------------


class TestSwitchModeSendStop:
    @pytest.mark.asyncio
    async def test_stop_without_stop_switch(self):
        cover = _make_switch_cover()
        await cover._send_stop()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_off", "switch.open"),
        ]

    @pytest.mark.asyncio
    async def test_stop_with_stop_switch(self):
        """Stop switch is not valid in switch mode; it must be ignored."""
        cover = _make_switch_cover(stop_switch="switch.stop")
        await cover._send_stop()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_off", "switch.open"),
        ]


class TestSwitchModeSendStopOrdering:
    """_send_stop turns off whichever relay is actually driving the motor
    FIRST, so the cover stops immediately, and never waits for the second
    (inactive) relay's confirmation.

    Order never matters for turning a relay OFF (the up/down interlock in
    _send_open/_send_close only protects against turning one ON while the
    other is still on) — but turning off the already-off relay first
    needlessly delays the active relay's turn_off, which under
    wait_for_confirmation means waiting out a full (irrelevant) confirmation
    before the command that actually stops the motor is even sent. And even
    turned off second, waiting for ITS confirmation would inflate
    auto_stop_if_necessary's measured stop-confirmation delay by an unrelated
    duration that has no bearing on when the cover actually stopped — see
    _stop_and_correct_overshoot in cover_base.py — so it is always
    fire-and-forget, regardless of wait_for_confirmation.
    """

    @pytest.mark.asyncio
    async def test_open_active_turns_off_open_first(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.open": "on", "switch.close": "off"})

        await cover._send_stop()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.open"),
            _ha("turn_off", "switch.close"),
        ]

    @pytest.mark.asyncio
    async def test_close_active_turns_off_close_first(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.open": "off", "switch.close": "on"})

        await cover._send_stop()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_off", "switch.open"),
        ]

    @pytest.mark.asyncio
    async def test_neither_active_keeps_default_order(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.open": "off", "switch.close": "off"})

        await cover._send_stop()

        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.close"),
            _ha("turn_off", "switch.open"),
        ]

    @pytest.mark.asyncio
    async def test_open_active_blocks_first_close_never_blocks_second(self):
        """The reordering applies under wait_for_confirmation too — this is
        exactly the scenario that made the ordering bug severe: a redundant
        confirmed turn_off on the inactive relay was delaying the real stop
        by a full BLE confirmation round-trip. The now-second (inactive)
        relay never blocks, regardless of wait_for_confirmation — its
        confirmation has no bearing on when the cover actually stopped, and
        waiting for it would inflate the measured stop-confirmation delay
        (see _stop_and_correct_overshoot)."""
        cover = _make_switch_cover(wait_for_confirmation=True)
        _set_switch_states(cover, {"switch.open": "on", "switch.close": "off"})

        await cover._send_stop()

        assert _blocking_flags(cover.hass.services.async_call) == [True, False]
        assert _calls(cover.hass.services.async_call) == [
            _ha("turn_off", "switch.open", blocking=True),
            _ha("turn_off", "switch.close", blocking=False),
        ]


# ---------------------------------------------------------------------------
# wait_for_confirmation option
# ---------------------------------------------------------------------------
#
# cover_base.py starts the travel timer as soon as _send_open/_send_close
# return, assuming the relay call already completed. For a relay that confirms
# asynchronously over an unreliable transport (a SwitchBot Bot over BLE, with
# observed 1-5s connection delays), a non-blocking call returns before the
# relay is actually on — the timer would start counting before the motor has
# actually started moving, decoupling tracked position from physical position.
# wait_for_confirmation (default False, matching every other mode) opts a
# cover into blocking instead. _send_stop and _interlock_off block for the
# same reason: so that whatever runs next (a new command, the external-echo
# guard) is acting on a relay state that is actually confirmed, not merely
# requested.


def _blocking_flags(mock: AsyncMock):
    """Extract the blocking argument (4th positional) from each call."""
    return [c.args[3] for c in mock.call_args_list]


class TestSwitchModeBlockingCallsDefaultOff:
    """wait_for_confirmation defaults to False: fire-and-forget, unchanged
    from every other mode — zero behavior change for existing wired-relay
    covers that never configure this option."""

    @pytest.mark.asyncio
    async def test_send_open_calls_are_not_blocking(self):
        cover = _make_switch_cover()
        await cover._send_open()

        assert _blocking_flags(cover.hass.services.async_call) == [False, False]

    @pytest.mark.asyncio
    async def test_send_close_calls_are_not_blocking(self):
        cover = _make_switch_cover()
        await cover._send_close()

        assert _blocking_flags(cover.hass.services.async_call) == [False, False]

    @pytest.mark.asyncio
    async def test_send_stop_calls_are_not_blocking(self):
        cover = _make_switch_cover()
        await cover._send_stop()

        assert _blocking_flags(cover.hass.services.async_call) == [False, False]

    @pytest.mark.asyncio
    async def test_interlock_off_call_is_not_blocking(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.close": "on"})

        with patch(_CALL_LATER, return_value=MagicMock()):
            await cover._interlock_off(cover._close_switch_entity_id)

        assert _blocking_flags(cover.hass.services.async_call) == [False]


class TestSwitchModeBlockingCallsEnabled:
    """wait_for_confirmation=True blocks the relay call(s) that actually
    drive the motor until confirmed. _send_stop's second (inactive) relay
    is the one exception — see TestSwitchModeSendStopOrdering."""

    @pytest.mark.asyncio
    async def test_send_open_calls_are_blocking(self):
        cover = _make_switch_cover(wait_for_confirmation=True)
        await cover._send_open()

        assert _blocking_flags(cover.hass.services.async_call) == [True, True]

    @pytest.mark.asyncio
    async def test_send_close_calls_are_blocking(self):
        cover = _make_switch_cover(wait_for_confirmation=True)
        await cover._send_close()

        assert _blocking_flags(cover.hass.services.async_call) == [True, True]

    @pytest.mark.asyncio
    async def test_send_stop_first_call_blocks_second_never_blocks(self):
        """Neither switch is on here, so the default (close-first) order
        applies — close is "first" and blocks; open is "second" and never
        blocks, regardless of wait_for_confirmation (see
        TestSwitchModeSendStopOrdering for the case where open is active)."""
        cover = _make_switch_cover(wait_for_confirmation=True)
        await cover._send_stop()

        assert _blocking_flags(cover.hass.services.async_call) == [True, False]

    @pytest.mark.asyncio
    async def test_interlock_off_call_is_blocking(self):
        cover = _make_switch_cover(wait_for_confirmation=True)
        _set_switch_states(cover, {"switch.close": "on"})

        with patch(_CALL_LATER, return_value=MagicMock()):
            await cover._interlock_off(cover._close_switch_entity_id)

        assert _blocking_flags(cover.hass.services.async_call) == [True]


# ---------------------------------------------------------------------------
# Observe-path up/down software interlock (issue #99)
# ---------------------------------------------------------------------------

# Where _mark_switch_pending schedules its safety timeout — patched to a no-op
# so tests don't schedule real timers.
_CALL_LATER = "custom_components.cover_time_based.cover_base.async_call_later"


def _set_switch_states(cover, states):
    """Wire cover.hass.states.get(entity_id) to return the given on/off states.

    `states` maps entity_id -> "on"/"off"; anything absent reports as None.
    """

    def _get(entity_id):
        value = states.get(entity_id)
        if value is None:
            return None
        st = MagicMock()
        st.state = value
        return st

    cover.hass.states.get = MagicMock(side_effect=_get)


class TestSwitchModeObserveInterlock:
    """When a direction relay is observed turning ON externally, the opposite
    relay must be turned OFF (software interlock) without cancelling the move."""

    @pytest.mark.asyncio
    async def test_external_open_turns_close_off_and_still_tracks(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.close": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(cover, "async_open_cover", new_callable=AsyncMock) as track,
        ):
            await cover._handle_external_state_change("switch.open", "off", "on")

        assert _ha("turn_off", "switch.close") in _calls(cover.hass.services.async_call)
        track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_external_open_marks_close_echo_pending(self):
        """The interlock's own turn_off is marked pending so the echo isn't
        misread as a user releasing the close switch (which would stop us)."""
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.close": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(cover, "async_open_cover", new_callable=AsyncMock),
        ):
            await cover._handle_external_state_change("switch.open", "off", "on")

        assert cover._pending_switch.get("switch.close") == 1

    @pytest.mark.asyncio
    async def test_external_close_turns_open_off_and_still_tracks(self):
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.open": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(cover, "async_close_cover", new_callable=AsyncMock) as track,
        ):
            await cover._handle_external_state_change("switch.close", "off", "on")

        assert _ha("turn_off", "switch.open") in _calls(cover.hass.services.async_call)
        assert cover._pending_switch.get("switch.open") == 1
        track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_interlock_write_when_opposite_already_off(self):
        """If the opposite relay is already OFF there is nothing to interlock,
        so no relay write (and no spurious echo) is produced."""
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.close": "off"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(cover, "async_open_cover", new_callable=AsyncMock) as track,
        ):
            await cover._handle_external_state_change("switch.open", "off", "on")

        assert cover.hass.services.async_call.call_count == 0
        assert "switch.close" not in cover._pending_switch
        track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_external_off_stops_without_interlock_write(self):
        """The OFF (relay released) path is unchanged: stop, no relay write."""
        cover = _make_switch_cover()
        _set_switch_states(cover, {})

        with patch.object(cover, "async_stop_cover", new_callable=AsyncMock) as stop:
            await cover._handle_external_state_change("switch.open", "on", "off")

        stop.assert_awaited_once()
        assert cover.hass.services.async_call.call_count == 0

    @pytest.mark.asyncio
    async def test_interlock_off_echo_does_not_trigger_stop(self):
        """End-to-end: the interlock's turn_off event, when it arrives back via
        _async_switch_state_changed, is echo-filtered and does NOT stop us."""
        cover = _make_switch_cover()
        _set_switch_states(cover, {"switch.close": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(cover, "async_open_cover", new_callable=AsyncMock),
            patch.object(cover, "async_stop_cover", new_callable=AsyncMock) as stop,
            patch.object(cover, "async_write_ha_state"),
            patch.object(cover, "_entity_unavailable", return_value=False),
        ):
            # 1. open relay observed ON externally → interlock turns close OFF
            await cover._handle_external_state_change("switch.open", "off", "on")
            assert cover._pending_switch.get("switch.close") == 1

            # 2. the close relay's resulting OFF event arrives
            event = MagicMock()
            old = MagicMock()
            old.state = "on"
            new = MagicMock()
            new.state = "off"
            event.data = {
                "entity_id": "switch.close",
                "old_state": old,
                "new_state": new,
            }
            await cover._async_switch_state_changed(event)

        assert "switch.close" not in cover._pending_switch
        stop.assert_not_awaited()


class TestSwitchModeTiltObserveInterlock:
    """Dual-motor tilt relays also latch in switch mode, so observing one tilt
    direction turn ON externally must turn the opposite tilt relay OFF — the
    same interlock as travel (the tilt driver path already does this)."""

    @pytest.mark.asyncio
    async def test_external_tilt_open_turns_tilt_close_off_and_still_tracks(self):
        cover = _make_switch_cover(
            tilt_open_switch="switch.tilt_open",
            tilt_close_switch="switch.tilt_close",
        )
        _set_switch_states(cover, {"switch.tilt_close": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(
                cover, "async_open_cover_tilt", new_callable=AsyncMock
            ) as track,
        ):
            await cover._handle_external_tilt_state_change(
                "switch.tilt_open", "off", "on"
            )

        assert _ha("turn_off", "switch.tilt_close") in _calls(
            cover.hass.services.async_call
        )
        assert cover._pending_switch.get("switch.tilt_close") == 1
        track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_external_tilt_close_turns_tilt_open_off_and_still_tracks(self):
        cover = _make_switch_cover(
            tilt_open_switch="switch.tilt_open",
            tilt_close_switch="switch.tilt_close",
        )
        _set_switch_states(cover, {"switch.tilt_open": "on"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(
                cover, "async_close_cover_tilt", new_callable=AsyncMock
            ) as track,
        ):
            await cover._handle_external_tilt_state_change(
                "switch.tilt_close", "off", "on"
            )

        assert _ha("turn_off", "switch.tilt_open") in _calls(
            cover.hass.services.async_call
        )
        assert cover._pending_switch.get("switch.tilt_open") == 1
        track.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_tilt_interlock_write_when_opposite_already_off(self):
        cover = _make_switch_cover(
            tilt_open_switch="switch.tilt_open",
            tilt_close_switch="switch.tilt_close",
        )
        _set_switch_states(cover, {"switch.tilt_close": "off"})

        with (
            patch(_CALL_LATER, return_value=MagicMock()),
            patch.object(
                cover, "async_open_cover_tilt", new_callable=AsyncMock
            ) as track,
        ):
            await cover._handle_external_tilt_state_change(
                "switch.tilt_open", "off", "on"
            )

        assert cover.hass.services.async_call.call_count == 0
        assert "switch.tilt_close" not in cover._pending_switch
        track.assert_awaited_once()


class TestNonSwitchModesHaveNoInterlock:
    """Toggle and pulse modes don't latch a direction relay, so their observe
    path must not write to the relays (no interlock)."""

    @pytest.mark.asyncio
    async def test_pulse_observe_open_writes_no_relay(self, make_cover):
        cover = make_cover(control_mode=CONTROL_MODE_PULSE)
        _set_switch_states(cover, {"switch.close": "on"})

        with patch.object(cover, "async_open_cover", new_callable=AsyncMock):
            await cover._handle_external_state_change("switch.open", "off", "on")

        assert cover.hass.services.async_call.call_count == 0

    @pytest.mark.asyncio
    async def test_toggle_observe_open_writes_no_relay(self, make_cover):
        cover = make_cover(control_mode=CONTROL_MODE_TOGGLE)
        _set_switch_states(cover, {"switch.close": "on"})

        with patch.object(cover, "async_open_cover", new_callable=AsyncMock):
            await cover._handle_external_state_change("switch.open", "off", "on")

        assert cover.hass.services.async_call.call_count == 0
