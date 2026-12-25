import unittest

from nullscape_detector.config import validate_config
from nullscape_detector.scenario_music import ScenarioMusicManager


class CelestialRuleTests(unittest.TestCase):
    def test_encounter_and_fight(self):
        matches = ScenarioMusicManager._matches
        rule = {"audio_path": "track.wav", "celestial_encounter": 3, "celestial_fight": "yes"}
        self.assertTrue(matches(rule, True, False, None, None, None, 3, True))
        self.assertFalse(matches(rule, True, False, None, None, None, 2, True))
        self.assertFalse(matches(rule, True, False, None, None, None, 3, False))
        self.assertFalse(matches(rule, False, False, None, None, None, 3, True))
        rule["celestial_fight"] = "no"
        self.assertTrue(matches(rule, True, False, None, None, None, 3, False))
        self.assertFalse(matches(rule, True, False, None, None, None, 3, True))

    def test_config_roundtrip(self):
        rule = {"id": "test", "name": "Track", "audio_path": "track.wav",
                "celestial_encounter": 5, "celestial_fight": "yes"}
        clean = validate_config({"music_rules": [rule]})["music_rules"][0]
        self.assertEqual(clean["celestial_encounter"], 5)
        self.assertEqual(clean["celestial_fight"], "yes")
        rule["celestial_encounter"] = 99
        rule["celestial_fight"] = "invalid"
        clean = validate_config({"music_rules": [rule]})["music_rules"][0]
        self.assertIsNone(clean["celestial_encounter"])
        self.assertEqual(clean["celestial_fight"], "any")
