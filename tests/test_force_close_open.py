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
from unittest.mock import AsyncMock, patch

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
        confused by the in-progress opposite-direction tracking. Reversing an
        active move settles first (see _settle_before_force_reverse)."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP

        settle = AsyncMock()
        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=settle
        ):
            await cover.force_close()

        settle.assert_awaited()  # settled before energising the close relay
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        assert cover.travel_calc._travel_to_position == 0
        assert cover.travel_calc._last_known_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_reverse_turns_off_opposite_relay_before_settle(
        self, make_cover
    ):
        """Mechanical safety: force_close over an active opening move turns the
        open relay OFF and settles BEFORE the close relay is energised — it does
        not flip the relays back-to-back (which could drive the motor both ways
        while the open relay is still releasing)."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_open_cover()  # open relay driven on
        cover.hass.services.async_call.reset_mock()

        order = {}

        async def settle():
            order["before"] = len(_ha_calls(cover))

        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=settle
        ):
            await cover.force_close()

        calls = _ha_calls(cover)
        before = order["before"]
        # Everything before the settle is a stop (turn_off) — no relay is
        # energised yet.
        assert before > 0
        assert all(c.args[1] == "turn_off" for c in calls[:before])
        # The close relay is energised only after the settle.
        close_on = [
            i
            for i, c in enumerate(calls)
            if c.args[1] == "turn_on" and c.args[2].get("entity_id") == "switch.close"
        ]
        assert close_on and close_on[0] >= before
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

        settle = AsyncMock()
        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=settle
        ):
            await cover.force_open()

        settle.assert_awaited()  # settled before energising the open relay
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

    @pytest.mark.asyncio
    async def test_force_open_reports_opening_through_the_hold(self, make_cover):
        """State stays 'opening' for the whole force op -- including the endpoint
        tail where travel_calc has stopped -- then reverts once released."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        # Endpoint tail: tracker frozen at 100 (not traveling), hold still active.
        cover.travel_calc.set_position(100)
        assert cover.is_opening is True
        assert cover.is_closing is False
        # Released → reverts to real motion (tracker stopped ⇒ not opening).
        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover.is_opening is False
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_close_reports_closing_through_the_hold(self, make_cover):
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()
        cover.travel_calc.set_position(0)
        assert cover.is_closing is True
        assert cover.is_opening is False
        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover.is_closing is False
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_hold_direction_does_not_leak_into_movement_decisions(
        self, make_cover
    ):
        """The force direction is a *reporting* override only: the travel-axis
        helper the in-motion/reversal checks use keeps following real motion, so
        during the tail is_opening is True while _travel_axis_opening is not."""
        cover = _switch_cover(make_cover)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        cover.travel_calc.set_position(100)  # tail: tracker stopped
        assert cover.is_opening is True  # reported "opening"
        assert cover._travel_axis_opening() is False  # but not for decisions
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_close_animates_from_current_not_from_100(self, make_cover):
        """A force_close from 50% must report starting at ~50% and animate down,
        not jump to 100% (the assumed opposite endpoint the full-time drive is
        seeded from). It reaches the 1% hold at the real (proportional) time and
        stays there through the over-drive, then snaps to 0."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()
        assert cover._force_target == 0
        assert cover._force_start_pos == 50

        # Drive seeds travel_calc at 100, but the report starts at the current 50.
        cover.travel_calc.set_position(100)
        assert cover.current_cover_position == 50
        # Tracker moved 25 from its seed → reported 25 (physical estimate).
        cover.travel_calc.set_position(75)
        assert cover.current_cover_position == 25
        # Physical close done (tracker moved the full 50) → held at 1%.
        cover.travel_calc.set_position(50)
        assert cover.current_cover_position == 1
        # Endpoint tail: tracker frozen at 0 through the over-drive, still held.
        cover.travel_calc.set_position(0)
        assert cover.current_cover_position == 1
        # Released → snaps to 0.
        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover.current_cover_position == 0
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_open_animates_from_current_not_from_0(self, make_cover):
        """Mirror of the close case: force_open from 50% reports from ~50% up to
        the 99% hold, not a jump down to 0%."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        assert cover._force_start_pos == 50

        cover.travel_calc.set_position(0)
        assert cover.current_cover_position == 50
        cover.travel_calc.set_position(25)
        assert cover.current_cover_position == 75
        cover.travel_calc.set_position(50)  # physical open done
        assert cover.current_cover_position == 99
        cover.travel_calc.set_position(100)  # endpoint tail, still held
        assert cover.current_cover_position == 99
        with patch.object(cover, "async_write_ha_state"):
            cover._finish_force_if_active()
        assert cover.current_cover_position == 100
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_close_setup_never_flashes_100(self, make_cover):
        """Every HA state write during force_close setup must already report the
        remapped position, not the assumed-100 seed the drive is started from —
        otherwise the UI flashes to 100% before animating down."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        seen = []
        with patch.object(
            cover,
            "async_write_ha_state",
            side_effect=lambda *a, **k: seen.append(cover.current_cover_position),
        ):
            await cover.force_close()
        reported = [p for p in seen if p is not None]
        assert reported, "expected at least one state write during setup"
        assert 100 not in seen
        assert max(reported) <= 50  # never above the 50% start
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_open_setup_never_flashes_0(self, make_cover):
        """Mirror: force_open setup must not flash the assumed-0 seed."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        seen = []
        with patch.object(
            cover,
            "async_write_ha_state",
            side_effect=lambda *a, **k: seen.append(cover.current_cover_position),
        ):
            await cover.force_open()
        reported = [p for p in seen if p is not None]
        assert reported
        assert min(reported) >= 50  # never below the 50% start
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_set_position_during_force_hold_moves_from_reported(self, make_cover):
        """Interrupting a force_open sitting at 99% with 'close to 30%' must
        close from the *reported* ~99%, not the raw assume-0 seed. Reproduces
        the "send close-to-30% while waiting at 99%, things get weird" report."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        cover.travel_calc.set_position(100)  # tail: raw tracker at the 100 seed
        assert cover.current_cover_position == 99  # but reported 99

        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=AsyncMock()
        ):
            await cover.async_set_cover_position(position=30)

        assert cover._force_target is None
        assert cover.travel_calc._travel_to_position == 30
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        # Re-presented at the reported 99 (not the raw 100 seed) before moving,
        # so the close runs from 99 → 30.
        assert cover.travel_calc._last_known_position == 99
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_set_position_mid_force_drive_uses_reported_direction(
        self, make_cover
    ):
        """The severe case: mid-drive the raw tracker lags far behind the
        reported position, so without the snap a 'go to 30%' would read the raw
        seed and move the WRONG way. It must close from the reported position."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        # Mid-drive: raw tracker at 20 (assume-0 seed animating up), reported 70.
        cover.travel_calc.set_position(20)
        assert cover.current_cover_position == 70

        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=AsyncMock()
        ):
            await cover.async_set_cover_position(position=30)

        # From reported 70 → 30 is a CLOSE; from the raw 20 it would (wrongly)
        # have been an OPEN.
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        assert cover.travel_calc._travel_to_position == 30
        assert cover.travel_calc._last_known_position == 70
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_stop_during_force_hold_snaps_to_reported(self, make_cover):
        """A plain stop during a force hold leaves the tracker at the reported
        estimate, not the raw seed."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        cover.travel_calc.set_position(20)  # reported 70
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_stop_cover()
        assert cover._force_target is None
        assert cover.current_cover_position == 70
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_interrupt_represents_force_as_in_progress_not_reached(
        self, make_cover
    ):
        """The supersession step re-presents the tracker as an in-progress move
        toward the force endpoint at the reported position — traveling, NOT
        position-reached, force direction preserved. Keeping position_reached
        False is what stops a stray in-flight auto_stop tick from the force drive
        from firing endpoint handling in the middle of the new command."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()  # seeds travel_calc 0 → 100, reported ~50

        with patch.object(cover, "async_write_ha_state"):
            cover._clear_force_hold()  # the supersession step

        assert cover._force_target is None
        assert cover.travel_calc.is_traveling()
        assert not cover.position_reached()
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_stale_auto_stop_after_interrupt_is_noop(self, make_cover):
        """A leftover auto_stop task from the force drive, running right after
        the interrupt re-presents the move, must NOT stop the new move's motor —
        the tracker is not position-reached, so auto_stop is a no-op. This is the
        core of the "reacts weird / keeps moving with the relay already off"
        report."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        with patch.object(cover, "async_write_ha_state"):
            cover._clear_force_hold()
        cover.hass.services.async_call.reset_mock()
        with patch.object(cover, "async_write_ha_state"):
            await cover.auto_stop_if_necessary()  # the stale tick
        assert cover.hass.services.async_call.call_count == 0  # no spurious stop
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_interrupt_reversal_stops_then_reverses(self, make_cover):
        """A reversing interrupt runs the normal stop → settle → reverse path
        (not a raw relay flip): the settle runs and the close relay ends on."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()
        cover.travel_calc.set_position(20)  # reported 70, was opening
        settle = AsyncMock()
        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=settle
        ):
            await cover.async_set_cover_position(position=30)
        settle.assert_awaited()  # settle-before-reverse actually ran
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_DOWN
        on_calls = [c for c in _ha_calls(cover) if c.args[1] == "turn_on"]
        assert any(c.args[2].get("entity_id") == "switch.close" for c in on_calls)
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_interrupt_force_close_moves_from_reported(self, make_cover):
        """Symmetric to the force_open interrupt: interrupting a force_close and
        setting a higher position opens from the reported estimate, correct
        direction."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(50)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()  # seeds travel_calc 100 → 0
        cover.travel_calc.set_position(80)  # raw 80 → reported max(1, 50+(80-100))=30
        assert cover.current_cover_position == 30
        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=AsyncMock()
        ):
            await cover.async_set_cover_position(position=70)
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        assert cover.travel_calc._travel_to_position == 70
        # Opens from ~30 (the reported estimate); allow a ±1 for the sub-second
        # progress the still-moving tracker makes during the interrupt's awaits.
        assert 29 <= cover.travel_calc._last_known_position <= 30
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_interrupt_same_direction_retargets_immediately(self, make_cover):
        """Interrupting a force_open with a still-higher target keeps opening and
        just retargets the tracker — no reversal, no settle — so it reacts
        immediately (the motor is left running)."""
        cover = _switch_cover(make_cover)
        cover.travel_calc.set_position(30)
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_open()  # start=30, seeds 0 → 100
        cover.travel_calc.set_position(40)  # raw 40 → reported min(99, 30+40)=70
        assert cover.current_cover_position == 70
        settle = AsyncMock()
        with patch.object(cover, "async_write_ha_state"), patch.object(
            cover, "_direction_change_delay", new=settle
        ):
            await cover.async_set_cover_position(position=90)
        settle.assert_not_awaited()  # same direction → no settle
        assert cover.travel_calc.travel_direction == TravelStatus.DIRECTION_UP
        assert cover.travel_calc._travel_to_position == 90
        await _cancel_tasks(cover)

    @pytest.mark.asyncio
    async def test_force_from_unknown_position_keeps_full_sweep(self, make_cover):
        """With no known start (fresh/unknown tracker) the report falls back to
        the assumed opposite endpoint — the original full-sweep animation."""
        cover = _switch_cover(make_cover)  # travel_calc starts unknown
        with patch.object(cover, "async_write_ha_state"):
            await cover.force_close()
        assert cover._force_start_pos is None
        cover.travel_calc.set_position(100)
        assert cover.current_cover_position == 100  # full sweep from 100
        cover.travel_calc.set_position(1)
        assert cover.current_cover_position == 1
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
