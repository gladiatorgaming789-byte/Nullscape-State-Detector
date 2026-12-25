import unittest

from nullscape_detector.config import PHASES, default_config, validate_config


class ScenarioMusicConfigTests(unittest.TestCase):
    def test_default_configuration_has_no_music_rules(self):
        self.assertEqual(default_config()["music_rules"], [])

    def test_valid_rule_is_preserved_and_normalized(self):
        raw = {
            "music_rules": [{
                "id": "  extreme-final  ",
                "name": "  Find Your Spark  ",
                "audio_path": r"C:\Music\Find Your Spark.mp3",
                "enabled": True,
                "final_stand": "yes",
                "difficulty": " Extreme ",
                "phase": "Collapse",
                "stop_on_exit": True,
            }]
        }
        rules = validate_config(raw)["music_rules"]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["id"], "extreme-final")
        self.assertEqual(rules[0]["name"], "Find Your Spark")
        self.assertEqual(rules[0]["difficulty"], "Extreme")
        self.assertEqual(rules[0]["phase"], "Collapse")

    def test_advanced_rule_settings_are_validated_and_preserved(self):
        rules = validate_config({"music_rules": [{
            "id": "advanced", "name": "Advanced", "audio_path": "advanced.mp3",
            "priority": 1200, "match_mode": "any",
            "exclude_conditions": {"difficulty": " Casual ", "phase": "Collapse",
                                   "celestial_encounter": 4, "celestial_fight": "yes"},
        }]})["music_rules"]
        self.assertEqual(rules[0]["priority"], 1000)
        self.assertEqual(rules[0]["match_mode"], "any")
        self.assertEqual(rules[0]["exclude_conditions"]["difficulty"], "Casual")
        self.assertEqual(rules[0]["exclude_conditions"]["phase"], "Collapse")
        self.assertEqual(rules[0]["exclude_conditions"]["celestial_encounter"], 4)
        self.assertEqual(rules[0]["exclude_conditions"]["celestial_fight"], "yes")

    def test_invalid_advanced_rule_settings_fall_back_safely(self):
        rules = validate_config({"music_rules": [{
            "id": "invalid-advanced", "name": "Invalid", "audio_path": "invalid.wav",
            "priority": True, "match_mode": "xor",
            "exclude_conditions": {"phase": "Unknown", "celestial_encounter": True,
                                   "celestial_fight": "maybe"},
        }]})["music_rules"]
        self.assertEqual(rules[0]["priority"], 0)
        self.assertEqual(rules[0]["match_mode"], "all")
        self.assertEqual(rules[0]["exclude_conditions"]["phase"], "any")
        self.assertIsNone(rules[0]["exclude_conditions"]["celestial_encounter"])
        self.assertEqual(rules[0]["exclude_conditions"]["celestial_fight"], "any")

    def test_lobby_phase_and_include_lobby_setting_are_preserved(self):
        rules = validate_config({"music_rules": [
            {"id": "any-lobby", "name": "Any", "audio_path": "any.mp3",
             "phase": "any", "include_lobby": True},
            {"id": "only-lobby", "name": "Lobby", "audio_path": "lobby.mp3",
             "phase": "Lobby"},
        ]})["music_rules"]
        self.assertTrue(rules[0]["include_lobby"])
        self.assertEqual(rules[1]["phase"], "Lobby")
        self.assertFalse(rules[1]["include_lobby"])

    def test_invalid_and_duplicate_rules_are_discarded(self):
        base = {
            "id": "same",
            "name": "Track",
            "audio_path": "track.mp3",
            "final_stand": "yes",
            "phase": PHASES[0],
        }
        raw = {"music_rules": [
            base,
            dict(base),
            {"id": "bad", "name": "No path", "audio_path": ""},
            {"id": "unhashable", "name": "Bad condition", "audio_path": "x.mp3", "final_stand": []},
        ]}
        rules = validate_config(raw)["music_rules"]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["id"], "same")

    def test_invalid_phase_and_final_stand_fall_back_to_any(self):
        rules = validate_config({"music_rules": [{
            "id": "one",
            "name": "One",
            "audio_path": "one.wav",
            "final_stand": "sometimes",
            "phase": "Unknown",
        }]})["music_rules"]
        self.assertEqual(rules[0]["final_stand"], "any")
        self.assertEqual(rules[0]["phase"], "any")


if __name__ == "__main__":
    unittest.main()
