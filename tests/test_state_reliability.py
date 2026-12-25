import tempfile
import unittest
from pathlib import Path

from nullscape_detector.log_monitor import RobloxLogMonitor
from nullscape_detector.log_parser import identify_final_stand
from nullscape_detector.state_engine import StateEngine
from nullscape_detector.pixel_detector import PixelReading


class ExplicitStateTransitionTests(unittest.TestCase):
    def test_lobby_is_default_when_no_gameplay_phase_is_detected(self):
        engine = StateEngine()
        self.assertEqual(engine.state.phase, "Lobby")
        reading = PixelReading(10, 10, (1, 2, 3), None, False, 100.0, "No unique color match")
        engine.update_pixel(reading)
        self.assertEqual(engine.state.phase, "Lobby")

    def test_stale_gameplay_phase_returns_to_lobby_only_once(self):
        engine = StateEngine()
        engine.update_pixel(PixelReading(10, 10, (1, 2, 3), "Collapse", True, 100.0))
        self.assertEqual(engine.state.phase, "Collapse")
        self.assertEqual(engine.expire_stale(now=106.0), ["pixel"])
        self.assertEqual(engine.state.phase, "Lobby")
        self.assertEqual(engine.expire_stale(now=107.0), [])

    def test_any_new_level_ends_final_stand_without_time_grace(self):
        engine = StateEngine()
        engine.update_level(29)
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        self.assertTrue(engine.state.in_final_stand)
        engine.update_level(30)
        self.assertFalse(engine.state.in_final_stand)
        self.assertEqual(engine.state.music, "Not in Final Stand")
        self.assertIn("Final Stand ended", engine.state.last_transition_reason)

    def test_initial_level_does_not_clear_a_music_match(self):
        engine = StateEngine()
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.update_level(17)
        self.assertTrue(engine.state.in_final_stand)

    def test_unknown_level_clears_final_stand_even_when_level_is_already_unknown(self):
        engine = StateEngine()
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.update_level(None)
        self.assertFalse(engine.state.in_final_stand)
        self.assertEqual(engine.state.music, "No Final Stand identifier detected")

    def test_repeated_same_level_is_not_a_transition(self):
        engine = StateEngine()
        engine.update_level(17)
        reason = engine.state.last_transition_reason
        engine.update_level(17)
        self.assertEqual(engine.state.last_transition_reason, reason)

    def test_session_reset_clears_all_log_derived_state(self):
        engine = StateEngine()
        engine.update_level(29)
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.reset_session()
        self.assertFalse(engine.state.in_final_stand)
        self.assertEqual(engine.state.level, "No level detected")
        self.assertIsNone(engine.state.log_updated)
        self.assertEqual(engine.state.last_transition_reason, "Log session reset")


class DuplicateLogEventTests(unittest.TestCase):
    def test_same_identifier_and_level_is_emitted_once_per_session(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text("old contents\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write("[FLog::CreatorOutput] FindYourFlame\n")
                handle.write("[FLog::CreatorOutput] FindYourFlame\n")
            monitor._read_new()
            music_events = [value for kind, value in events if kind == "music"]
            self.assertEqual(len(music_events), 1)
            duplicate_diagnostics = [value for kind, value in events if kind == "diagnostic" and "Duplicate" in value.get("message", "")]
            self.assertEqual(len(duplicate_diagnostics), 1)


if __name__ == "__main__":
    unittest.main()
