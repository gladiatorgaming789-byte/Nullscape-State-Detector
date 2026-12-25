import unittest

from nullscape_detector.scenario_engine import ScenarioEngine
from nullscape_detector.celestial_tracker import CelestialEncounterTracker


class ScenarioEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = ScenarioEngine()

    def evaluate(self, **overrides):
        values = {
            "connected": True,
            "phase": "Regular Round",
            "level": 41,
            "difficulty": "Casual",
            "final_stand": False,
            "celestial_encounter": None,
            "celestial_fight": False,
        }
        values.update(overrides)
        return self.engine.evaluate(**values)

    def test_combines_phase_level_and_difficulty_without_losing_independent_values(self):
        snapshot, changed = self.evaluate()
        self.assertEqual(snapshot.headline, "Regular Round")
        self.assertIn("Level 41", snapshot.label)
        self.assertIn("Casual", snapshot.label)
        self.assertEqual(changed, ())

    def test_final_stand_and_celestial_fight_take_headline_priority(self):
        snapshot, _ = self.evaluate(final_stand=True, celestial_encounter=3)
        self.assertEqual(snapshot.headline, "Final Stand")
        self.assertIn("Celestial encounter 3", snapshot.label)

        snapshot, _ = self.evaluate(final_stand=True, celestial_encounter=3, celestial_fight=True)
        self.assertEqual(snapshot.headline, "Celestial Fight")
        self.assertIn("Final Stand", snapshot.label)
        self.assertIn("Level 41", snapshot.label)

    def test_missing_phase_defaults_to_lobby_without_guessing_other_values(self):
        snapshot, _ = self.evaluate(phase=None, level=None, difficulty=None)
        self.assertEqual(snapshot.headline, "Lobby")
        self.assertEqual(snapshot.phase, "Lobby")
        self.assertIsNone(snapshot.level)
        self.assertIsNone(snapshot.difficulty)

    def test_invalid_values_are_rejected_and_disconnection_clears_active_fight(self):
        snapshot, _ = self.evaluate(level=True, phase="Unknown phase", celestial_encounter=9, celestial_fight=True)
        self.assertIsNone(snapshot.level)
        self.assertEqual(snapshot.phase, "Lobby")
        self.assertIsNone(snapshot.celestial_encounter)
        self.assertTrue(snapshot.celestial_fight, "fight state is independent of missing phase/level metadata")

        disconnected, changed = self.evaluate(connected=False, celestial_fight=True)
        self.assertEqual(disconnected.headline, "Disconnected")
        self.assertIn("connection", changed)
        self.assertFalse(disconnected.celestial_fight)

    def test_repeated_identical_telemetry_does_not_create_scenario_transitions(self):
        self.evaluate()
        _, changed = self.evaluate(difficulty="  Casual  ")
        self.assertEqual(changed, ())
        _, changed = self.evaluate(level=42)
        self.assertEqual(changed, ("level",))

    def test_reset_starts_a_new_transition_baseline(self):
        self.evaluate()
        self.engine.reset()
        _, changed = self.evaluate(connected=False)
        self.assertEqual(changed, ())


class CelestialTrackerTests(unittest.TestCase):
    def test_encounters_require_strict_sequential_markers(self):
        tracker = CelestialEncounterTracker()
        markers = (
            "WERE YOU THE ONES TO WAKE ME?",
            "HAVE YOU NOT GOTTEN YOUR ANSWERS?",
            "NOTHING BUT INCESSANT NOISE.",
            "YOU ARE A PLAGUE, LIKE THE REST OF THEM.",
            "ENOUGH.",
        )
        self.assertIsNone(tracker.process("[FLog::CreatorOutput] ENOUGH."))
        for encounter, marker in enumerate(markers, 1):
            event = tracker.process("[FLog::CreatorOutput] " + marker)
            self.assertEqual(event["encounter"], encounter)
            self.assertIsNone(tracker.process("[FLog::CreatorOutput] " + marker))

    def test_fight_boundaries_are_confirmed_and_repeatable(self):
        tracker = CelestialEncounterTracker()
        start = "[FLog::CreatorOutput] table: 0xABC YOU SHALL WILT IN THIS DANCE WITH ME."
        end = "[FLog::CreatorOutput] table: 0xDEF YOU HOLD WHAT THAT FLOWER ROTTED WITHOUT,"
        self.assertEqual(tracker.process(start)["state"], "started")
        self.assertIsNone(tracker.process(start))
        self.assertEqual(tracker.process(end)["state"], "ended")
        self.assertEqual(tracker.process(start)["state"], "started")


if __name__ == "__main__":
    unittest.main()
