import unittest

from nullscape_detector.config import PHASES, default_config, validate_config
from nullscape_detector.log_parser import identify_final_stand, parse_creator_output
from nullscape_detector.pixel_detector import identify_phase, match_rgb


class LogParserTests(unittest.TestCase):
    def test_creator_output_payload(self):
        self.assertEqual(
            parse_creator_output("[12.3] [FLog::CreatorOutput] FindYourFlame"),
            "FindYourFlame",
        )

    def test_ignores_other_log_categories(self):
        self.assertIsNone(identify_final_stand("[12.3] [FLog::Network] FindYourFlame"))

    def test_identifies_both_music_markers(self):
        self.assertEqual(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame").identifier, "FindYourFlame")
        self.assertEqual(identify_final_stand("[x] [FLog::CreatorOutput] ItDoesntEndHere").identifier, "ItDoesntEndHere")

    def test_identifier_must_be_a_token(self):
        self.assertIsNone(identify_final_stand("[x] [FLog::CreatorOutput] NotFindYourFlameExtra"))


class PixelTests(unittest.TestCase):
    def test_channel_tolerance(self):
        self.assertTrue(match_rgb((250, 251, 252), (255, 255, 255), 5))
        self.assertFalse(match_rgb((249, 251, 252), (255, 255, 255), 5))

    def test_phase_identification_and_ambiguity(self):
        colors = {phase: None for phase in PHASES}
        tolerances = {phase: 5 for phase in PHASES}
        colors["Regular Round"] = [255, 255, 255]
        colors["Collapse"] = [170, 210, 240]
        self.assertEqual(identify_phase((255, 255, 255), colors, tolerances), "Regular Round")
        self.assertIsNone(identify_phase((0, 0, 0), colors, tolerances))
        colors["Collapse"] = [255, 255, 255]
        self.assertIsNone(identify_phase((255, 255, 255), colors, tolerances))


class ConfigTests(unittest.TestCase):
    def test_missing_or_invalid_config_uses_safe_defaults(self):
        config = validate_config({"pixel": {"x": "bad", "colors": {"Collapse": [300, 1, 2]}}})
        self.assertIsNone(config["pixel"]["x"])
        self.assertIsNone(config["pixel"]["colors"]["Collapse"])
        self.assertEqual(config["pixel"]["tolerances"]["Collapse"], 18)

    def test_default_colors_are_uncalibrated(self):
        config = default_config()
        self.assertTrue(all(config["pixel"]["colors"][phase] is None for phase in PHASES))


if __name__ == "__main__":
    unittest.main()
