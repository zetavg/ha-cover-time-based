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


class TestForceHoldPosition:
    """A force_open/force_close holds the reported position one step short of
    the endpoint (and reports not-yet-closed for a force_close) until the whole
    guaranteed drive -- including its endpoint tail -- completes, then snaps to
    the exact endpoint. The hold is force-only; ordinary moves are unaffected."""

    @pytest.mark.asyncio
    async def test_force_open_holds_at_99_then_snaps_to_100(self, make_cover):
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        assert cover._force_target == 100

        # Travel timer elapsed: the tracker sits at the endpoint, but the hold
        # keeps the reported position one step short until the op completes.
        cover.travel_calc.set_position(100)
        assert cover.current_cover_position == 99

        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover._force_target is None
        assert cover.current_cover_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_close_holds_at_1_and_not_closed_then_snaps(self, make_cover):
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()
        assert cover._force_target == 0

        cover.travel_calc.set_position(0)
        assert cover.current_cover_position == 1
        assert cover.is_closed is False

        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover._force_target is None
        assert cover.current_cover_position == 0
        assert cover.is_closed is True
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_plain_open_reports_100_immediately(self, make_cover):
        """The hold is force-only -- a plain open_cover still reports 100 as
        soon as the tracker reaches the endpoint (run-on stays invisible)."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        cover.travel_calc.set_position(100)
        assert cover._force_target is None
        assert cover.current_cover_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_delayed_stop_releases_hold(self, make_cover):
        """Real covers default to a 2s endpoint run-on, so the force move's
        final relay-off (and hold release) happens in _delayed_stop."""
        cover = _switch_cover(make_cover, endpoint_runon_time=2.0)
        cover._force_target = 100
        cover.travel_calc.set_position(100)
        with patch.object(cover, "async_write_ha_state"):
            await cover._delayed_stop(0)
        assert cover._force_target is None
        assert cover.current_cover_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_auto_stop_releases_hold_without_runon(self, make_cover):
        """With no run-on the relay stops immediately in auto_stop_if_necessary,
        which releases the hold at its tail (the deferred run-on path releases
        in _delayed_stop instead -- see test_delayed_stop_releases_hold)."""
        cover = _switch_cover(make_cover, endpoint_runon_time=0)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        cover.travel_calc.set_position(100)  # position_reached
        with patch.object(cover, "async_write_ha_state"):
            await cover.auto_stop_if_necessary()
        assert cover._force_target is None
        assert cover.current_cover_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_stop_releases_hold(self, make_cover):
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        assert cover._force_target == 100
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_stop_cover()
        assert cover._force_target is None
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_superseding_move_releases_hold(self, make_cover):
        """A plain close_cover taking over from an in-flight force_open drops
        the hold so the reported position follows the new move."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        assert cover._force_target == 100
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_close_cover()
        assert cover._force_target is None
        await _cancel_tasks(cover)


class TestAlwaysForce:
    """The always_force_open / always_force_close options route every full
    open/close (open_cover, close_cover, and set_cover_position to 100/0)
    through force_open/force_close, so reaching an endpoint always does the
    guaranteed full-time drive. Off by default; guarded to non-external
    commands; force_open/force_close call the move impls, so no recursion."""

    @pytest.mark.asyncio
    async def test_open_cover_routes_to_force_open(self, make_cover):
        """open_cover with always_force_open drives the full distance from the
        assumed opposite endpoint (like force_open), not a top-up from the
        tracked position, and engages the force hold."""
        cover = _switch_cover(make_cover, always_force_open=True)
        cover.travel_calc.set_position(95)  # tracker says nearly open
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        assert cover.travel_calc._last_known_position == 0  # cleared → full drive
        assert cover.travel_calc._travel_to_position == 100
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        assert cover._force_target == 100  # hold engaged
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_close_cover_routes_to_force_close(self, make_cover):
        cover = _switch_cover(make_cover, always_force_close=True)
        cover.travel_calc.set_position(5)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_close_cover()
        assert cover.travel_calc._last_known_position == 100
        assert cover.travel_calc._travel_to_position == 0
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        assert cover._force_target == 0
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_set_position_100_routes_to_force_open(self, make_cover):
        cover = _switch_cover(make_cover, always_force_open=True)
        cover.travel_calc.set_position(95)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_set_cover_position(position=100)
        assert cover.travel_calc._last_known_position == 0
        assert cover.travel_calc._travel_to_position == 100
        assert cover._force_target == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_set_position_0_routes_to_force_close(self, make_cover):
        cover = _switch_cover(make_cover, always_force_close=True)
        cover.travel_calc.set_position(5)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_set_cover_position(position=0)
        assert cover.travel_calc._last_known_position == 100
        assert cover.travel_calc._travel_to_position == 0
        assert cover._force_target == 0
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_off_by_default_open_is_not_forced(self, make_cover):
        """With the option off (default) a plain open is a normal top-up from
        the tracked position -- not cleared, no force hold."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(95)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        assert cover.travel_calc._last_known_position == 95  # not cleared
        assert cover._force_target is None
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_mid_position_set_is_not_forced(self, make_cover):
        """The routing is endpoint-only: a set to 50 is unaffected even with
        both options on."""
        cover = _switch_cover(
            make_cover, always_force_open=True, always_force_close=True
        )
        cover.travel_calc.set_position(10)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_set_cover_position(position=50)
        assert cover._force_target is None
        assert cover.travel_calc._travel_to_position == 50
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_external_open_is_not_forced(self, make_cover):
        """An externally-triggered open (wall switch) keeps the normal
        tracking path -- the integration must not impose a driven full-time
        force on a move that originated at the hardware."""
        cover = _switch_cover(make_cover, always_force_open=True)
        cover.travel_calc.set_position(95)
        cover._triggered_externally = True
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        cover._triggered_externally = False
        assert cover._force_target is None  # force not invoked
        assert cover.travel_calc._last_known_position == 95  # not cleared
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_open_does_not_recurse(self, make_cover):
        """force_open with always_force_open on terminates (it drives via the
        open impl, not the public open_cover the option reroutes)."""
        cover = _switch_cover(make_cover, always_force_open=True)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()  # would hang if it recursed
        assert cover._force_target == 100
        assert cover.travel_calc._travel_to_position == 100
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
