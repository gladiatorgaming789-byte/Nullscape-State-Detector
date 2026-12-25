import tempfile
import unittest
from pathlib import Path

from nullscape_detector.log_monitor import RobloxLogMonitor
from nullscape_detector.log_replay import replay_log_file
from nullscape_detector.log_parser import identify_final_stand
from nullscape_detector.state_engine import StateEngine


def rpc_line(level: int, extra: str = "") -> str:
    payload = (
        '[FLog::CreatorOutput] [BloxstrapRPC] '
        '{"command":"SetRichPresence","data":{"state":"Level ' + str(level) + '"'
        + (',"extra":"' + extra + '"' if extra else "")
        + '}}'
    )
    return payload


class ConfidenceTests(unittest.TestCase):
    def test_confidence_is_unknown_until_a_source_has_reported(self):
        engine = StateEngine()
        self.assertEqual(engine.confidence("level", now=100)["status"], "unknown")
        self.assertEqual(engine.confidence("pixel", now=100)["score"], 0.0)

    def test_confidence_degrades_from_high_to_medium_to_low(self):
        engine = StateEngine()
        engine.update_level(24)
        updated = engine.state.level_updated
        self.assertEqual(engine.confidence("level", now=updated + 10)["status"], "high")
        self.assertEqual(engine.confidence("level", now=updated + 120)["status"], "medium")
        self.assertEqual(engine.confidence("level", now=updated + 700)["status"], "low")

    def test_repeated_rpc_refreshes_freshness_without_transition(self):
        engine = StateEngine()
        engine.update_level(24)
        reason = engine.state.last_transition_reason
        old_updated = engine.state.level_updated
        engine.touch_level(24)
        self.assertGreaterEqual(engine.state.level_updated, old_updated)
        self.assertEqual(engine.state.last_transition_reason, reason)

    def test_stale_signals_expire_and_are_reported_once(self):
        engine = StateEngine()
        engine.update_pixel(type("Reading", (), {
            "timestamp": 100.0, "phase": "Collapse", "error": None
        })())
        engine.update_level(24)
        engine.update_difficulty("Extreme")
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.update_celestial(encounter=3, fight=True)
        expired = engine.expire_stale(now=engine.state.level_updated + 601)
        self.assertEqual(set(expired), {"pixel", "level", "difficulty", "celestial"})
        self.assertEqual(engine.state.level, "No level detected")
        self.assertTrue(engine.state.in_final_stand, "event-based Final Stand remains active until an explicit exit")
        self.assertIsNone(engine.state.difficulty)
        self.assertIsNone(engine.state.celestial_encounter)
        self.assertFalse(engine.state.celestial_fight)
        self.assertEqual(engine.expire_stale(now=engine.state.level_updated or 999999), [])

    def test_session_identity_resets_all_log_derived_values(self):
        engine = StateEngine()
        engine.start_session("session-a")
        engine.update_level(29)
        engine.update_difficulty("Extreme")
        engine.update_music(identify_final_stand("[x] [FLog::CreatorOutput] FindYourFlame"))
        engine.update_celestial(encounter=2, fight=True)
        engine.start_session("session-b")
        self.assertEqual(engine.state.session_id, "session-b")
        self.assertEqual(engine.state.level, "No level detected")
        self.assertIsNone(engine.state.difficulty)
        self.assertFalse(engine.state.in_final_stand)
        self.assertIsNone(engine.state.celestial_encounter)
        self.assertFalse(engine.state.celestial_fight)


class BoundedMonitorTests(unittest.TestCase):
    def test_each_poll_reads_bounded_bytes_and_processes_at_most_ten_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text(("[FLog::CreatorOutput] harmless output\\n") * 200, encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor.MAX_BYTES_PER_POLL = 1024
            monitor._switch_file(path, skip_existing=False)
            monitor._read_new()
            self.assertEqual(monitor.status.lines_processed, 10)
            self.assertGreater(monitor.status.pending_lines, 0)
            self.assertLess(monitor._offset, path.stat().st_size)


class PriorityTests(unittest.TestCase):
    def test_level_transition_has_priority_over_final_stand_marker_on_same_line(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Player.log"
            path.write_text(rpc_line(41) + "\n" + rpc_line(42, "ItDoesntEndHere") + "\n", encoding="utf-8")
            events = []
            monitor = RobloxLogMonitor([directory], lambda kind, value: events.append((kind, value)))
            monitor._switch_file(path, skip_existing=False)
            monitor._read_new()
            self.assertIn(("level", 41), events)
            self.assertIn(("level", 42), events)
            self.assertFalse(any(kind == "music" for kind, _ in events))
            diagnostics = [value for kind, value in events if kind == "diagnostic"]
            self.assertTrue(any("higher-priority level-transition" in item.get("message", "") for item in diagnostics))


class ReplayTests(unittest.TestCase):
    def test_replay_uses_live_detection_pipeline_without_mutating_a_live_monitor(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recorded.log"
            path.write_text(
                rpc_line(12) + "\n"
                + "[FLog::CreatorOutput] FindYourFlame\n"
                + rpc_line(13, "ItDoesntEndHere") + "\n",
                encoding="utf-8",
            )
            live_events = []
            live = RobloxLogMonitor([directory], lambda kind, value: live_events.append((kind, value)))
            live.status.current_level = 77
            result = replay_log_file(path)
            self.assertEqual(result["lines_processed"], 3)
            self.assertEqual(result["pending_lines"], 0)
            self.assertTrue(any("Final Stand identifier: FindYourFlame" in item["message"] for item in result["detections"]))
            self.assertTrue(any("higher-priority level-transition" in item["message"] for item in result["detections"]))
            self.assertEqual(live.status.current_level, 77)
            self.assertEqual(live_events, [])

    def test_replay_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                replay_log_file(Path(directory) / "missing.log")


if __name__ == "__main__":
    unittest.main()
