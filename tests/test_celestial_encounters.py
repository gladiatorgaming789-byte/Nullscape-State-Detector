import unittest

from nullscape_detector.celestial_tracker import CelestialEncounterTracker


def creator_line(dialogue):
    return f"[FLog::CreatorOutput] table: 0xfa0015df9afa7e75 {dialogue}"


class CelestialEncounterTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = CelestialEncounterTracker()

    def test_encounter_progression_uses_distinctive_markers(self):
        expected = [
            (1, "WERE YOU THE ONES TO WAKE ME?"),
            (2, "HAVE YOU NOT GOTTEN YOUR ANSWERS?"),
            (3, "NOTHING BUT INCESSANT NOISE."),
            (4, "YOU ARE A PLAGUE, LIKE THE REST OF THEM."),
            (5, "ENOUGH."),
        ]
        for number, marker in expected:
            with self.subTest(encounter=number):
                event = self.tracker.process(creator_line(marker))
                self.assertEqual(event["kind"], "encounter")
                self.assertEqual(event["encounter"], number)
                self.assertEqual(event["details"], marker)

    def test_repeated_dialogue_does_not_regress_or_duplicate_encounter(self):
        self.assertEqual(self.tracker.process(creator_line("WERE YOU THE ONES TO WAKE ME?"))["encounter"], 1)
        self.assertIsNone(self.tracker.process(creator_line("WERE YOU THE ONES TO WAKE ME?")))
        self.assertEqual(self.tracker.process(creator_line("HAVE YOU NOT GOTTEN YOUR ANSWERS?"))["encounter"], 2)
        self.assertIsNone(self.tracker.process(creator_line("WERE YOU THE ONES TO WAKE ME?")))
        self.assertIsNone(self.tracker.process(creator_line("HAVE YOU NOT GOTTEN YOUR ANSWERS?")))

    def test_encounter_three_marker_disambiguates_repeated_encounter_two_lines(self):
        self.tracker.process(creator_line("HAVE YOU NOT GOTTEN YOUR ANSWERS?"))
        self.assertIsNone(self.tracker.process(creator_line("YOUR KINDS CURIOSITY DISGUSTS ME.")))
        event = self.tracker.process(creator_line("NOTHING BUT INCESSANT NOISE."))
        self.assertEqual(event["encounter"], 3)

    def test_out_of_order_encounter_five_is_ignored(self):
        self.assertIsNone(self.tracker.process(creator_line("ENOUGH.")))
        self.assertIsNone(self.tracker.process(creator_line("YOU ARE NOT ENOUGH.")))
        self.assertEqual(self.tracker.encounter, 0)

    def test_encounter_three_marker_disambiguates_repeated_encounter_two_lines(self):
        self.tracker.process(creator_line("WERE YOU THE ONES TO WAKE ME?"))
        self.tracker.process(creator_line("HAVE YOU NOT GOTTEN YOUR ANSWERS?"))
        self.assertIsNone(self.tracker.process(creator_line("YOUR KINDS CURIOSITY DISGUSTS ME.")))
        event = self.tracker.process(creator_line("NOTHING BUT INCESSANT NOISE."))
        self.assertEqual(event["encounter"], 3)

    def test_fight_start_and_end_are_separate_transitions(self):
        start = self.tracker.process(creator_line("YOU SHALL WILT IN THIS DANCE WITH ME."))
        self.assertEqual((start["kind"], start["state"]), ("fight", "started"))
        self.assertIsNone(self.tracker.process(creator_line("YOU SHALL WILT IN THIS DANCE WITH ME.")))
        end = self.tracker.process(creator_line("YOU HOLD WHAT THAT FLOWER ROTTED WITHOUT,"))
        self.assertEqual((end["kind"], end["state"]), ("fight", "ended"))
        self.assertIsNone(self.tracker.process(creator_line("YOU HOLD WHAT THAT FLOWER ROTTED WITHOUT,")))

    def test_ignores_other_categories_and_unrelated_lines(self):
        self.assertIsNone(self.tracker.process("[FLog::CreatorWarning] ENOUGH."))
        self.assertIsNone(self.tracker.process(creator_line("Stop spectating")))
        self.assertIsNone(self.tracker.process(creator_line("YOU ARE NOT ENOUGH.")))

    def test_case_insensitive_and_variable_pointer(self):
        event = self.tracker.process(
            "[FLog::CreatorOutput] table: 0x123abc were you the ones to wake me?"
        )
        self.assertEqual(event["encounter"], 1)

    def test_reset_clears_encounter_and_fight_state(self):
        self.tracker.process(creator_line("YOU SHALL WILT IN THIS DANCE WITH ME."))
        self.tracker.reset()
        event = self.tracker.process(creator_line("WERE YOU THE ONES TO WAKE ME?"))
        self.assertEqual(event["encounter"], 1)
        start = self.tracker.process(creator_line("YOU SHALL WILT IN THIS DANCE WITH ME."))
        self.assertEqual(start["state"], "started")


if __name__ == "__main__":
    unittest.main()
