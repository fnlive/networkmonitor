"""Unit tests for network monitor parsing and outage tracking."""

from argparse import ArgumentTypeError
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from monitor import (
    OutageTracker,
    clear_outage_state,
    format_duration,
    load_outage_state,
    parse_target,
    parse_windows_gateway,
    positive_float,
    save_outage_state,
)


class OutageTrackerTests(unittest.TestCase):
    """Verify outage events and duration formatting."""

    def setUp(self) -> None:
        """Create a fresh tracker and reference timestamp for each test."""
        self.tracker = OutageTracker(failure_threshold=1)
        self.started_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    def test_records_outage_start_and_recovery_duration(self) -> None:
        """Record outage start and elapsed duration on recovery."""
        started = self.tracker.observe(False, self.started_at)
        recovered = self.tracker.observe(
            True, self.started_at + timedelta(seconds=83)
        )

        self.assertIn("OUTAGE STARTED", started)
        self.assertIn("duration=00:01:23", recovered)

    def test_does_not_repeat_outage_events_while_status_is_unchanged(self) -> None:
        """Emit events only when the observed availability changes."""
        self.assertIn("OUTAGE STARTED", self.tracker.observe(False, self.started_at))

        self.assertIsNone(
            self.tracker.observe(False, self.started_at + timedelta(seconds=30))
        )
        self.assertIn(
            "CONNECTION RESTORED",
            self.tracker.observe(True, self.started_at + timedelta(seconds=60)),
        )
        self.assertIsNone(
            self.tracker.observe(True, self.started_at + timedelta(seconds=90))
        )

    def test_formats_durations_longer_than_a_day(self) -> None:
        """Keep total hours rather than wrapping at one day."""
        self.assertEqual(format_duration(90061), "25:01:01")

    def test_requires_consecutive_failures_before_outage(self) -> None:
        """Ignore a short disturbance that is interrupted by success."""
        tracker = OutageTracker(failure_threshold=3)

        self.assertIsNone(tracker.observe(False, self.started_at))
        self.assertIsNone(
            tracker.observe(False, self.started_at + timedelta(seconds=30))
        )
        self.assertIsNone(tracker.observe(True, self.started_at + timedelta(seconds=60)))
        self.assertIsNone(
            tracker.observe(False, self.started_at + timedelta(seconds=90))
        )
        self.assertIsNone(
            tracker.observe(False, self.started_at + timedelta(seconds=120))
        )
        event = tracker.observe(False, self.started_at + timedelta(seconds=150))

        self.assertIn("OUTAGE STARTED", event)

    def test_uses_first_failed_check_as_outage_start(self) -> None:
        """Measure outage duration from the start of the failed sequence."""
        tracker = OutageTracker(failure_threshold=3)
        tracker.observe(False, self.started_at)
        tracker.observe(False, self.started_at + timedelta(seconds=30))
        event = tracker.observe(False, self.started_at + timedelta(seconds=60))

        self.assertIn("at 2026-12-30T12:00:00+00:00", event)

    def test_requires_consecutive_successes_before_recovery(self) -> None:
        """Do not recover until the configured success threshold is met."""
        tracker = OutageTracker(failure_threshold=1, recovery_threshold=2)
        tracker.observe(False, self.started_at)

        self.assertIsNone(tracker.observe(True, self.started_at + timedelta(seconds=30)))
        event = tracker.observe(True, self.started_at + timedelta(seconds=60))

        self.assertIn("CONNECTION RESTORED", event)
        self.assertIn("duration=00:01:00", event)

    def test_can_resume_an_outage_after_restart(self) -> None:
        """Continue an outage loaded from persisted process state."""
        tracker = OutageTracker(
            outage_started=self.started_at,
            recovery_threshold=1,
        )

        event = tracker.observe(True, self.started_at + timedelta(seconds=83))

        self.assertIn("CONNECTION RESTORED", event)
        self.assertIn("duration=00:01:23", event)


class OutageStateTests(unittest.TestCase):
    """Verify persistent outage state for process restarts."""

    def test_saves_loads_and_clears_outage_state(self) -> None:
        """Round-trip an active outage timestamp and then clear it."""
        started_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            state_file = Path(directory) / "monitor.log.state.json"
            save_outage_state(state_file, started_at)

            self.assertEqual(load_outage_state(state_file), started_at)

            clear_outage_state(state_file)
            self.assertFalse(state_file.exists())


class TargetParsingTests(unittest.TestCase):
    """Verify command-line value parsing and gateway selection."""

    def test_parses_host_and_port(self) -> None:
        """Return the host and numeric port for a valid target."""
        self.assertEqual(parse_target("example.com:443"), ("example.com", 443))

    def test_rejects_out_of_range_port(self) -> None:
        """Reject ports outside the valid TCP port range."""
        with self.assertRaises(ArgumentTypeError):
            parse_target("example.com:70000")

    def test_rejects_non_finite_interval(self) -> None:
        """Reject non-finite interval values."""
        with self.assertRaises(ArgumentTypeError):
            positive_float("nan")

    def test_selects_windows_default_route_with_lowest_metric(self) -> None:
        """Choose the default route with the lowest metric."""
        output = (
            "Network Destination Netmask Gateway Interface Metric\n"
            "0.0.0.0 0.0.0.0 192.168.1.1 192.168.1.10 25\n"
            "0.0.0.0 0.0.0.0 192.168.1.2 192.168.1.10 50\n"
        )

        self.assertEqual(parse_windows_gateway(output), "192.168.1.1")


if __name__ == "__main__":
    unittest.main()
