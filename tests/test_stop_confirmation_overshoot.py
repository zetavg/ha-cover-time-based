"""Stop-confirmation overshoot correction (wait_for_confirmation, Layer 2).

auto_stop_if_necessary freezes travel_calc at the calculated target the
instant the travel timer decides to stop. TravelCalculator's elapsed-time
model clamps at that target once reached and never extrapolates past it, so
for a relay that confirms the stop asynchronously (e.g. a SwitchBot Bot over
BLE), the motor keeps running for however long that confirmation takes and
the extra distance is otherwise silently lost — the tracked position ends up
short of the physical position by that amount, every single stop.

When wait_for_confirmation is on, the integration now measures the actual
confirmation delay and pushes the frozen position past the target by that
amount, in the direction of travel. This is scoped tightly: only a plain
travel stop (not tilt-motor settle, not a self-stopping endpoint, not
endpoint run-on, not a shared-motor tilt move) in switch mode with
wait_for_confirmation enabled. Every other mode/config, and every tilt path,
is completely unaffected — verified below alongside the correction itself.
"""

import asyncio

import pytest
from unittest.mock import patch

from homeassistant.const import SERVICE_CLOSE_COVER, SERVICE_OPEN_COVER

from custom_components.cover_time_based.cover import (
    CONTROL_MODE_SWITCH,
    CONTROL_MODE_TOGGLE,
)
from custom_components.cover_time_based.travel_calculator import TravelStatus

_TIME_PATCH = "custom_components.cover_time_based.cover_base.time"


async def _cancel_tasks(cover):
    tasks = getattr(cover.hass, "_test_tasks", [])
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
        tasks.clear()


def _switch_cover(make_cover, **kwargs):
    return make_cover(
        control_mode=CONTROL_MODE_SWITCH,
        travel_time_close=30,
        travel_time_open=30,
        **kwargs,
    )


class TestOvershootCorrectionApplied:
    """wait_for_confirmation=True corrects the frozen position for however
    long the stop actually took to confirm."""

    @pytest.mark.asyncio
    async def test_closing_overshoot_pushes_position_lower(self, make_cover):
        cover = _switch_cover(make_cover, wait_for_confirmation=True)
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(50)  # naive target already reached

        with (
            patch(_TIME_PATCH) as mock_time,
            patch.object(cover, "async_write_ha_state"),
        ):
            # 3s confirmation delay on a 30s full travel -> 10% overshoot.
            mock_time.time.side_effect = [1000.0, 1003.0]
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 40
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_opening_overshoot_pushes_position_higher(self, make_cover):
        cover = _switch_cover(make_cover, wait_for_confirmation=True)
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_OPEN_COVER
        cover.travel_calc.set_position(50)

        with (
            patch(_TIME_PATCH) as mock_time,
            patch.object(cover, "async_write_ha_state"),
        ):
            mock_time.time.side_effect = [1000.0, 1003.0]
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 60
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_overshoot_clamps_at_physical_endpoint(self, make_cover):
        """A long confirmation delay near an endpoint clamps at 0, not negative."""
        cover = _switch_cover(
            make_cover, wait_for_confirmation=True, endpoint_runon_time=0
        )
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(5)

        with (
            patch(_TIME_PATCH) as mock_time,
            patch.object(cover, "async_write_ha_state"),
        ):
            # 10s delay -> 33% overshoot, far more than the 5% remaining.
            mock_time.time.side_effect = [1000.0, 1010.0]
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 0
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_no_correction_when_confirmation_is_instant(self, make_cover):
        """A zero-length confirmation leaves the naive target untouched."""
        cover = _switch_cover(make_cover, wait_for_confirmation=True)
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(50)

        with (
            patch(_TIME_PATCH) as mock_time,
            patch.object(cover, "async_write_ha_state"),
        ):
            mock_time.time.side_effect = [1000.0, 1000.0]
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 50
        await _cancel_tasks(cover)


class TestOvershootCorrectionScopedOff:
    """Everything outside switch-mode + wait_for_confirmation is unaffected —
    exact original behavior, not merely "close enough"."""

    @pytest.mark.asyncio
    async def test_switch_mode_without_wait_for_confirmation_is_unaffected(
        self, make_cover
    ):
        cover = _switch_cover(make_cover, wait_for_confirmation=False)
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(50)

        with patch.object(cover, "async_write_ha_state"):
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 50
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_other_control_modes_are_unaffected(self, make_cover):
        """Toggle mode has no wait_for_confirmation option at all —
        _relay_confirms_asynchronously() is the base class's default False."""
        cover = make_cover(
            control_mode=CONTROL_MODE_TOGGLE, travel_time_close=30, travel_time_open=30
        )
        assert cover._relay_confirms_asynchronously() is False
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(50)

        with patch.object(cover, "async_write_ha_state"):
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 50
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_inline_tilt_move_is_unaffected(self, make_cover):
        """A shared-motor (inline) tilt move must not get travel-time-based
        overshoot math applied to it, even with wait_for_confirmation=True."""
        cover = _switch_cover(
            make_cover,
            wait_for_confirmation=True,
            tilt_time_close=1.5,
            tilt_time_open=1.5,
            tilt_mode="inline",
        )
        cover.travel_calc.set_position(0)  # parked fully closed
        cover.tilt_calc.set_position(0)

        with (
            patch(_TIME_PATCH) as mock_time,
            patch.object(cover, "async_write_ha_state"),
        ):
            await cover.set_tilt_position(50)
            mock_time.time.side_effect = [1000.0, 1003.0]
            cover.tilt_calc.set_position(50)  # tilt reaches its target
            await cover.auto_stop_if_necessary()

        # Travel_calc (parked, untouched by this tilt move) must stay exactly
        # where it was -- no travel-time-based correction leaking in.
        assert cover.travel_calc.current_position() == 0
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_dual_motor_tilt_settle_is_unaffected(self, make_cover):
        """A dual-motor tilt move (separate tilt relay) takes the tilt-settle
        branch, not the corrected travel-stop branch."""
        cover = _switch_cover(
            make_cover,
            wait_for_confirmation=True,
            tilt_time_close=2.0,
            tilt_time_open=2.0,
            tilt_mode="dual_motor",
            tilt_open_switch="switch.tilt_open",
            tilt_close_switch="switch.tilt_close",
        )
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(0)

        with patch.object(cover, "async_write_ha_state"):
            await cover.set_tilt_position(100)
            cover.tilt_calc.set_position(100)
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.current_position() == 50
        await _cancel_tasks(cover)


class TestOvershootCorrectionRace:
    """A brand-new move starting while the old stop is still confirming must
    not have its tracking stomped by the (now stale) old correction."""

    @pytest.mark.asyncio
    async def test_new_move_during_confirmation_is_not_overwritten(self, make_cover):
        cover = _switch_cover(make_cover, wait_for_confirmation=True)
        cover._self_initiated_movement = True
        cover._last_command = SERVICE_CLOSE_COVER
        cover.travel_calc.set_position(50)

        async def _new_move_starts_mid_confirmation(*_args, **_kwargs):
            # Simulate a new command superseding this one while our stop
            # command is still awaiting confirmation.
            cover.travel_calc.start_travel(80)

        with (
            patch.object(
                cover,
                "_async_handle_command",
                side_effect=_new_move_starts_mid_confirmation,
            ),
            patch.object(cover, "async_write_ha_state"),
        ):
            await cover.auto_stop_if_necessary()

        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP, (
            "the new move must still be actively tracked, not overwritten by "
            "the superseded stop's correction"
        )
        assert cover.travel_calc._travel_to_position == 80
        await _cancel_tasks(cover)
