import unittest

from nullscape_detector.config import PHASES, default_config, validate_config
from nullscape_detector.log_parser import (
    identify_final_stand,
    parse_bloxstrap_level,
    parse_creator_output,
)
from nullscape_detector.pixel_detector import identify_phase, match_rgb
from nullscape_detector.state_engine import StateEngine


class LogParserTests(unittest.TestCase):
    def test_creator_output_payload(self):
        self.assertEqual(
            parse_creator_output("[12.3] [FLog::CreatorOutput] FindYourFlame"),
            "FindYourFlame",
        )

    def test_parses_real_roblox_timestamp_and_thread_prefix(self):
        line = (
            "2026-12-24T21:09:35.932Z,13665.932617,9f6c,6,Info "
            "[FLog::CreatorOutput] ItDoesntEndHere"
        )
        self.assertEqual(parse_creator_output(line), "ItDoesntEndHere")
        match = identify_final_stand(line)
        self.assertIsNotNone(match)
        self.assertEqual(match.identifier, "ItDoesntEndHere")
        self.assertEqual(match.label, "Final Stand (level 30+)")

    def test_regular_creator_output_is_not_a_music_match(self):
        line = (
            "2026-12-24T21:09:30.032Z,13660.032227,9f6c,6,Info "
            "[FLog::CreatorOutput] New State:  Completed"
        )
        self.assertEqual(parse_creator_output(line), "New State:  Completed")
        self.assertIsNone(identify_final_stand(line))

    def test_ignores_other_log_categories(self):
        self.assertIsNone(identify_final_stand("[12.3] [FLog::Network] FindYourFlame"))
        self.assertIsNone(identify_final_stand("[12.3] [FLog::CreatorWarning] FindYourFlame"))

    def test_does_not_match_similarly_named_dflog_category(self):
        self.assertIsNone(identify_final_stand("[12.3] [DFLog::CreatorOutput] FindYourFlame"))

    def test_identifies_both_music_markers(self):
        self.assertEqual(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame").identifier, "FindYourFlame")
        self.assertEqual(identify_final_stand("[x] [FLog::CreatorOutput] ItDoesntEndHere").identifier, "ItDoesntEndHere")

    def test_identifier_must_be_a_token(self):
        self.assertIsNone(identify_final_stand("[x] [FLog::CreatorOutput] NotFindYourFlameExtra"))

    def test_extracts_level_from_real_bloxstrap_rpc_line(self):
        line = (
            '2026-12-24T21:09:39.005Z,13669.005859,9f70,6,Info '
            '[FLog::CreatorOutput] [BloxstrapRPC] '
            '{"command":"SetRichPresence","data":{"details":"Nullscape - Casual Multiplayer",'
            '"startTime":1798136451,"state":"Level 41"}}'
        )
        self.assertEqual(parse_bloxstrap_level(line), 41)

    def test_level_parser_accepts_only_level_state(self):
        base = '[x] [FLog::CreatorOutput] [BloxstrapRPC] '
        self.assertEqual(parse_bloxstrap_level(base + '{"command":"SetRichPresence","data":{"state":"Level 7"}}'), 7)
        self.assertIsNone(parse_bloxstrap_level(base + '{"command":"SetRichPresence","data":{"state":"In lobby"}}'))
        self.assertIsNone(parse_bloxstrap_level(base + '{"command":"Other","data":{"state":"Level 7"}}'))

    def test_level_parser_ignores_malformed_or_unrelated_lines(self):
        self.assertIsNone(parse_bloxstrap_level('[x] [FLog::CreatorOutput] [BloxstrapRPC] {bad json'))
        self.assertIsNone(parse_bloxstrap_level('[x] [FLog::CreatorWarning] [BloxstrapRPC] {"command":"SetRichPresence","data":{"state":"Level 41"}}'))
        self.assertIsNone(parse_bloxstrap_level('[x] [FLog::CreatorOutput] random Level 41 text'))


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


class StateEngineTests(unittest.TestCase):
    def test_final_stand_activates_on_music_and_clears_on_level_change(self):
        engine = StateEngine()
        engine.update_level(41)  # Initial level establishes the baseline.
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] ItDoesntEndHere"))
        self.assertTrue(engine.state.in_final_stand)
        self.assertEqual(engine.state.music, "Final Stand (level 30+) — ItDoesntEndHere")

        engine.update_level(42)
        self.assertFalse(engine.state.in_final_stand)
        self.assertEqual(engine.state.music, "Not in Final Stand")

    def test_first_level_update_does_not_clear_new_music_detection(self):
        engine = StateEngine()
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.update_level(17)
        self.assertTrue(engine.state.in_final_stand)


if __name__ == "__main__":
    unittest.main()
