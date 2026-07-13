"""Tests for TravelCalculator edge cases."""

from unittest.mock import patch

from custom_components.cover_time_based.travel_calculator import (
    TravelCalculator,
    TravelStatus,
)


class TestTravelCalculatorEdgeCases:
    """Test edge cases not covered by integration tests."""

    def test_stop_when_position_none(self):
        """stop() on a fresh calculator with no known position does nothing."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        assert calc.current_position() is None
        calc.stop()
        assert calc.current_position() is None
        assert calc.travel_direction == TravelStatus.STOPPED

    def test_start_travel_when_position_none(self):
        """start_travel() with unknown position snaps to target immediately."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        assert calc._last_known_position is None
        calc.start_travel(50)
        assert calc.current_position() == 50
        assert calc.travel_direction == TravelStatus.STOPPED

    def test_is_opening(self):
        """is_opening() returns True when traveling upward."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(0)
        calc.start_travel(100)
        assert calc.is_opening() is True
        assert calc.is_closing() is False

    def test_is_closing(self):
        """is_closing() returns True when traveling downward."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(100)
        calc.start_travel(0)
        assert calc.is_closing() is True
        assert calc.is_opening() is False

    def test_is_not_opening_when_stopped(self):
        """is_opening() returns False when not traveling."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(50)
        assert calc.is_opening() is False

    def test_is_open(self):
        """is_open() returns True when at fully open position."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(100)
        assert calc.is_open() is True

    def test_is_not_open(self):
        """is_open() returns False when not at fully open position."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(0)
        assert calc.is_open() is False

    def test_position_returns_target_when_time_exceeded(self):
        """current_position() returns target when travel time has elapsed."""
        calc = TravelCalculator(travel_time_down=10, travel_time_up=10)
        calc.set_position(0)

        # Start travel, then advance time past the full travel duration
        with patch(
            "custom_components.cover_time_based.travel_calculator.time"
        ) as mock_time:
            mock_time.time.return_value = 1000.0
            calc.start_travel(100)
            # Now advance time past the travel duration (10s for full range)
            mock_time.time.return_value = 1020.0
            pos = calc.current_position()
            assert pos == 100

    def test_position_does_not_extrapolate_past_target_once_reached(self):
        """current_position() stays pinned at the target no matter how much
        more time passes — it never extrapolates past a reached target.

        This is why correcting for a delayed stop confirmation can't just be
        "call stop() later": by the time the confirmation arrives, the
        calculated position has already been clamped at the target for a
        while, so calling stop() then would freeze at that same value
        regardless of the extra elapsed time. See stop_at() below.
        """
        calc = TravelCalculator(travel_time_down=10, travel_time_up=10)
        calc.set_position(0)

        with patch(
            "custom_components.cover_time_based.travel_calculator.time"
        ) as mock_time:
            mock_time.time.return_value = 1000.0
            calc.start_travel(100)
            mock_time.time.return_value = 1020.0
            assert calc.current_position() == 100
            # Far more time passes before stop() is actually called (e.g. a
            # slow relay confirmation) -- still clamped at the same target.
            mock_time.time.return_value = 1025.0
            assert calc.current_position() == 100
            calc.stop()
            assert calc.current_position() == 100


class TestStopAt:
    """TravelCalculator.stop_at(position) — freeze at an explicit value."""

    def test_freezes_at_given_position(self):
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(100)
        calc.start_travel(0)

        calc.stop_at(43)

        assert calc.current_position() == 43
        assert calc.travel_direction == TravelStatus.STOPPED

    def test_clamps_above_position_open(self):
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(50)

        calc.stop_at(137)

        assert calc.current_position() == 100

    def test_clamps_below_position_closed(self):
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(50)

        calc.stop_at(-12)

        assert calc.current_position() == 0

    def test_result_is_stable_across_repeated_reads(self):
        """Matches stop()'s own idempotency: re-reading afterwards doesn't
        drift, since _travel_to_position == _last_known_position after."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(100)
        calc.start_travel(0)

        calc.stop_at(43)

        assert calc.current_position() == 43
        assert calc.current_position() == 43

    def test_can_correct_a_value_already_frozen_by_stop(self):
        """The intended use: stop() froze at the clamped target; stop_at()
        re-freezes at a corrected value past it."""
        calc = TravelCalculator(travel_time_down=30, travel_time_up=30)
        calc.set_position(100)

        with patch(
            "custom_components.cover_time_based.travel_calculator.time"
        ) as mock_time:
            mock_time.time.return_value = 1000.0
            calc.start_travel(50)
            # Travel time for a 50-point move at travel_time_down=30 is 15s.
            mock_time.time.return_value = 1015.0
            calc.stop()
            assert calc.current_position() == 50

            calc.stop_at(43)

        assert calc.current_position() == 43
