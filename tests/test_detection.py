import json
import tempfile
import unittest
from pathlib import Path

from nullscape_detector.config import PHASES, default_config, validate_config
from nullscape_detector.event_history import EventHistory
from nullscape_detector.log_monitor import RobloxLogMonitor
from nullscape_detector.log_parser import (
    identify_final_stand,
    parse_bloxstrap_level,
    parse_bloxstrap_difficulty,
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


    def test_extracts_difficulty_from_bloxstrap_rpc_details(self):
        line = (
            '[FLog::CreatorOutput] [BloxstrapRPC] '
            '{"command":"SetRichPresence","data":{"details":"Nullscape - Casual Multiplayer",'
            '"state":"Level 41"}}'
        )
        self.assertEqual(parse_bloxstrap_difficulty(line), "Casual")

    def test_difficulty_parser_rejects_unrelated_or_malformed_details(self):
        prefix = '[FLog::CreatorOutput] [BloxstrapRPC] '
        self.assertIsNone(parse_bloxstrap_difficulty(prefix + '{"command":"SetRichPresence","data":{"details":"Other - Casual Multiplayer"}}'))
        self.assertIsNone(parse_bloxstrap_difficulty(prefix + '{"command":"SetRichPresence","data":{"details":"Nullscape - Casual"}}'))
        self.assertIsNone(parse_bloxstrap_difficulty(prefix + '{bad json'))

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


class LogMonitorSessionTests(unittest.TestCase):
    def test_connection_status_is_a_snapshot_not_a_mutable_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "Player.log"
            log_path.write_text("initial", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(log_path)
            monitor.status.message = "Receiving Roblox log output"
            status = next(value for kind, value in events if kind == "status")
            self.assertEqual(status.message, "Connected; waiting for new log output")
            self.assertIsNotNone(status.session_id)


    def test_difficulty_and_level_are_processed_from_same_complete_rpc_line(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text("historical contents\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write('[FLog::CreatorOutput] [BloxstrapRPC] {"command":"SetRichPresence","data":{"details":"Nullscape - Casual Multiplayer","state":"Level 41"}}\n')
            monitor._read_new()
            self.assertIn(("difficulty", "Casual"), events)
            self.assertIn(("level", 41), events)

    def test_quiet_log_is_not_reported_as_disconnected(self):
        import time
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text("existing\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path)
            monitor._read_new()
            monitor._last_output_monotonic = time.monotonic() - monitor.QUIET_AFTER_SECONDS - 1
            monitor._read_new()
            messages = [value.message for kind, value in events if kind == "status"]
            self.assertIn("Connected; log is quiet (waiting for new lines)", messages)
            self.assertNotIn("No Roblox log found", messages)


    def test_partial_rpc_line_waits_for_terminator_before_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text("historical contents\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write('[FLog::CreatorOutput] [BloxstrapRPC] {"command":"SetRichPresence","data":{"details":"Nullscape - Casual Multiplayer",')
            monitor._read_new()
            self.assertFalse(any(kind == "difficulty" and value is not None for kind, value in events))
            with path.open("a", encoding="utf-8") as handle:
                handle.write('"state":"Level 41"}}\n')
            monitor._read_new()
            self.assertIn(("difficulty", "Casual"), events)
            self.assertIn(("level", 41), events)

    def test_truncated_log_is_reopened_as_a_fresh_session(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text(("x" * 1000) + "\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path)
            first_session = monitor.status.session_id
            monitor._read_new()
            path.write_text(
                '[FLog::CreatorOutput] [BloxstrapRPC] {"command":"SetRichPresence","data":{"details":"Nullscape - Hard Multiplayer","state":"Level 8"}}\n',
                encoding="utf-8",
            )
            monitor._read_new()
            self.assertNotEqual(first_session, monitor.status.session_id)
            self.assertIn(("difficulty", "Hard"), events)
            self.assertIn(("level", 8), events)


class EventHistoryTests(unittest.TestCase):
    def test_events_persist_with_session_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            history = EventHistory(path)
            event = history.add("Phase", "Phase changed", "Regular Round → Collapse", "session-abc")
            restored = EventHistory(path)
            self.assertEqual(len(restored.events), 1)
            self.assertEqual(restored.events[0]["id"], event["id"])
            self.assertEqual(restored.events[0]["session_id"], "session-abc")
            self.assertEqual(restored.events[0]["category"], "Phase")

    def test_history_is_bounded_to_configured_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            history = EventHistory(Path(directory) / "history.json", limit=2)
            history.add("Level", "Level changed", "Level 1 → Level 2", "s1")
            history.add("Level", "Level changed", "Level 2 → Level 3", "s1")
            history.add("Level", "Level changed", "Level 3 → Level 4", "s2")
            self.assertEqual(len(history.events), 2)
            self.assertIn("Level 3 → Level 4", [event["details"] for event in history.events])

    def test_clear_removes_saved_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            history = EventHistory(path)
            history.add("Connection", "Roblox connected", "log path", "session-1")
            history.clear()
            self.assertEqual(history.events, [])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["events"], [])

    def test_corrupt_history_starts_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            path.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(EventHistory(path).events, [])

    def test_rejects_unknown_event_category(self):
        with tempfile.TemporaryDirectory() as directory:
            history = EventHistory(Path(directory) / "history.json")
            with self.assertRaises(ValueError):
                history.add("Unknown", "Unexpected", "details")


if __name__ == "__main__":
    unittest.main()
