"""force_close / force_open services.

A plain close_cover/open_cover sizes its drive time off the *tracked*
position — efficient, but only as reliable as that tracking. force_close and
force_open instead clear the tracker first, so _async_move_to_endpoint takes
its existing "position unknown" path: assume the opposite endpoint and drive
the full configured travel time, regardless of what the tracker currently
believes (right or wrong) and regardless of whether the cover is already
moving in the opposite direction.
"""

import asyncio

import pytest
from unittest.mock import patch

from custom_components.cover_time_based.cover import CONTROL_MODE_SWITCH
from custom_components.cover_time_based.travel_calculator import TravelStatus


async def _cancel_tasks(cover):
    tasks = getattr(cover.hass, "_test_tasks", [])
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
        tasks.clear()


def _ha_calls(cover):
    return [
        c
        for c in cover.hass.services.async_call.call_args_list
        if c.args[0] == "homeassistant"
    ]


def _switch_cover(make_cover, **kwargs):
    return make_cover(
        control_mode=CONTROL_MODE_SWITCH,
        travel_time_close=30,
        travel_time_open=30,
        **kwargs,
    )


class TestForceClose:
    @pytest.mark.asyncio
    async def test_ignores_wrong_tracked_position(self, make_cover):
        """Even if the tracker (wrongly) believes the cover is nearly
        closed, force_close must still drive from the assumed opposite
        endpoint for the full configured close time, not a short top-up."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(5)

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        assert cover.travel_calc._last_known_position == 100
        assert cover.travel_calc._travel_to_position == 0
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_drives_full_time_even_when_tracker_already_says_closed(
        self, make_cover
    ):
        """A plain close_cover no-ops when already tracked at 0 (HA
        convention: a re-applied close is a no-op). force_close must still
        do a full drive -- the tracked 0 might be wrong."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(0)
        cover.hass.services.async_call.reset_mock()

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        assert cover.travel_calc._last_known_position == 100
        on_calls = [c for c in _ha_calls(cover) if c.args[1] == "turn_on"]
        assert any(c.args[2].get("entity_id") == "switch.close" for c in on_calls)
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_sends_close_relay_command(self, make_cover):
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        on_calls = [c for c in _ha_calls(cover) if c.args[1] == "turn_on"]
        assert any(c.args[2].get("entity_id") == "switch.close" for c in on_calls)
        off_calls = [c for c in _ha_calls(cover) if c.args[1] == "turn_off"]
        assert any(c.args[2].get("entity_id") == "switch.open" for c in off_calls)
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_overrides_an_in_progress_opening_move(self, make_cover):
        """Called while the cover is actively opening, force_close must
        still result in a full-distance closing move, not get stuck or
        confused by the in-progress opposite-direction tracking."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        assert cover.travel_calc._travel_to_position == 0
        assert cover.travel_calc._last_known_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_respects_wait_for_confirmation(self, make_cover):
        """force_close reuses the normal close_cover/interlock dispatch, so
        it honours wait_for_confirmation like any other move."""
        cover = _switch_cover(make_cover, wait_for_confirmation=True)
        cover.travel_calc.set_position(50)

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        blocking_flags = [c.args[3] for c in _ha_calls(cover)]
        assert True in blocking_flags
        await _cancel_tasks(cover)


class TestForceOpen:
    @pytest.mark.asyncio
    async def test_ignores_wrong_tracked_position(self, make_cover):
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(95)

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()

        assert cover.travel_calc._last_known_position == 0
        assert cover.travel_calc._travel_to_position == 100
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_drives_full_time_even_when_tracker_already_says_open(
        self, make_cover
    ):
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(100)
        cover.hass.services.async_call.reset_mock()

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()

        assert cover.travel_calc._last_known_position == 0
        on_calls = [c for c in _ha_calls(cover) if c.args[1] == "turn_on"]
        assert any(c.args[2].get("entity_id") == "switch.open" for c in on_calls)
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_overrides_an_in_progress_closing_move(self, make_cover):
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_close_cover()
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()

        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        assert cover.travel_calc._travel_to_position == 100
        assert cover.travel_calc._last_known_position == 0
        await _cancel_tasks(cover)


class TestForceCloseOpenOtherModes:
    """The full-drive behavior isn't switch-mode-specific -- it's driven by
    clearing the tracker before delegating to the normal close/open path,
    which every mode already handles."""

    @pytest.mark.asyncio
    async def test_force_close_works_on_toggle_mode(self, make_cover):
        from custom_components.cover_time_based.cover import CONTROL_MODE_TOGGLE

        cover = make_cover(
            control_mode=CONTROL_MODE_TOGGLE, travel_time_close=30, travel_time_open=30
        )
        cover.travel_calc.set_position(20)

        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()

        assert cover.travel_calc._last_known_position == 100
        assert cover.travel_calc._travel_to_position == 0
        await _cancel_tasks(cover)
