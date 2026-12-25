import tempfile
import unittest
from pathlib import Path

from nullscape_detector.event_history import EventHistory


class EventHistoryCategoryTests(unittest.TestCase):
    def test_celestial_fight_events_are_supported_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            history = EventHistory(path)

            entry = history.add(
                "Celestial Fight",
                "Encounter 2 detected",
                "HAVE YOU NOT GOTTEN YOUR ANSWERS?",
                "session-123",
            )

            self.assertEqual(entry["category"], "Celestial Fight")
            self.assertEqual(entry["event"], "Encounter 2 detected")
            self.assertEqual(history.events[-1]["details"], "HAVE YOU NOT GOTTEN YOUR ANSWERS?")

            reloaded = EventHistory(path)
            self.assertEqual(reloaded.events, history.events)

    def test_scenario_events_are_supported_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            history = EventHistory(path)
            entry = history.add(
                "Scenario",
                "Combined scenario changed",
                "Celestial Fight · Extreme · Level 42",
                "session-scenario",
            )
            self.assertEqual(entry["category"], "Scenario")
            reloaded = EventHistory(path)
            self.assertEqual(reloaded.events[-1]["details"], "Celestial Fight · Extreme · Level 42")

    def test_unknown_categories_are_still_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            history = EventHistory(Path(directory) / "events.json")
            with self.assertRaises(ValueError):
                history.add("Unknown Category", "Should fail")


if __name__ == "__main__":
    unittest.main()
