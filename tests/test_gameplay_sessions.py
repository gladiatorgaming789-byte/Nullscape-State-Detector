import json
import tempfile
import unittest
from pathlib import Path

from nullscape_detector.gameplay_sessions import GameplaySessionStore


class GameplaySessionTests(unittest.TestCase):
    def make_store(self, directory):
        return GameplaySessionStore(Path(directory) / "sessions.json")

    def establish_gameplay(self, store, token="log-a", now=1000.0):
        store.on_log_connected(token, now_epoch=now)
        store.on_level(41)
        store.on_difficulty("Casual")
        return store.active_session

    def test_session_starts_only_after_level_and_difficulty_are_known(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            store.on_log_connected("log-a", now_epoch=1000)
            store.on_level(41)
            self.assertIsNone(store.active_session)
            store.on_difficulty("Casual")
            self.assertIsNotNone(store.active_session)
            self.assertEqual(store.active_session["start_level"], 41)
            self.assertEqual(store.active_session["difficulty"], "Casual")

    def test_phase_time_and_final_stand_are_accumulated(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store)
            store.on_phase("Regular Round", now_epoch=1000)
            store.on_phase("Collapse", now_epoch=1012)
            store.on_final_stand("ItDoesntEndHere")
            store.on_final_stand("ItDoesntEndHere")
            store.on_log_disconnected(now_epoch=1020)
            store.close_current("Test finished", now_epoch=1020)
            session = store.sessions[-1]
            self.assertEqual(session["phase_seconds"]["Regular Round"], 12)
            self.assertEqual(session["phase_seconds"]["Collapse"], 8)
            self.assertEqual(session["phase_counts"]["Regular Round"], 1)
            self.assertEqual(session["phase_counts"]["Collapse"], 1)
            self.assertEqual(session["final_stand_entries"], 1)
            self.assertFalse(session["complete"])
            self.assertIn("unconfirmed", session["end_reason"])

    def test_reconnect_with_same_context_preserves_session(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store, now=1000)
            session_id = store.active_session["id"]
            store.on_log_disconnected(now_epoch=1010)
            store.on_log_connected("log-b", now_epoch=1040)
            store.on_level(41)
            store.on_difficulty("Casual")
            self.assertEqual(store.active_session["id"], session_id)
            self.assertEqual(store.active_session["log_tokens"], ["log-a", "log-b"])

    def test_changed_level_after_reconnect_starts_new_session(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store, now=1000)
            old_id = store.active_session["id"]
            store.on_log_disconnected(now_epoch=1010)
            store.on_log_connected("log-b", now_epoch=1040)
            store.on_level(42)
            store.on_difficulty("Hard")
            self.assertNotEqual(store.active_session["id"], old_id)
            self.assertEqual(store.active_session["difficulty"], "Hard")
            self.assertEqual(store.active_session["start_level"], 42)
            self.assertEqual(len(store.sessions), 1)
            self.assertIn("unconfirmed", store.sessions[0]["end_reason"])

    def test_restart_recovers_active_session_as_unconfirmed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store)
            store.on_phase("Collapse", now_epoch=1000)
            restored = self.make_store(directory)
            self.assertIsNone(restored.active_session)
            self.assertEqual(len(restored.sessions), 1)
            self.assertFalse(restored.sessions[0]["complete"])
            self.assertIn("restarted", restored.sessions[0]["end_reason"])

    def test_level_range_tracks_minimum_and_maximum_observed_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store)
            store.on_level(44)
            store.on_level(39)
            session = store.active_session
            self.assertEqual(session["min_level"], 39)
            self.assertEqual(session["max_level"], 44)
            self.assertEqual([item["value"] for item in session["level_history"]], [41, 44, 39])

    def test_celestial_encounters_and_fight_durations_are_recorded_once(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store)
            store.on_celestial_encounter(2, "Encounter marker")
            store.on_celestial_encounter(2, "Duplicate marker")
            store.on_celestial_encounter(3, "Next encounter")
            store.on_celestial_fight(True, "Fight start", now_epoch=100)
            store.on_celestial_fight(True, "Duplicate start", now_epoch=105)
            store.on_celestial_fight(False, "Fight end", now_epoch=118)
            session = store.active_session
            self.assertEqual([item["value"] for item in session["celestial_encounter_history"]], [2, 3])
            self.assertEqual(session["celestial_fight_count"], 1)
            self.assertEqual(session["celestial_fight_seconds"], 18.0)
            self.assertFalse(session["celestial_fight_active"])

    def test_disconnect_closes_active_celestial_timer_as_unconfirmed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.make_store(directory)
            self.establish_gameplay(store)
            store.on_celestial_fight(True, now_epoch=200)
            store.on_log_disconnected(now_epoch=212)
            session = store.active_session
            self.assertEqual(session["celestial_fight_seconds"], 12.0)
            self.assertFalse(session["celestial_fight_active"])
            self.assertTrue(any(
                event["event"] == "Celestial fight timing ended"
                for event in session["events"]
            ))

    def test_sessions_persist_and_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.json"
            store = GameplaySessionStore(path, limit=1)
            self.establish_gameplay(store)
            store.on_log_disconnected(now_epoch=1010)
            restored = GameplaySessionStore(path, limit=1)
            self.assertEqual(len(restored.sessions), 1)
            self.assertEqual(restored.sessions[0]["difficulty"], "Casual")
            self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["sessions"])


if __name__ == "__main__":
    unittest.main()
