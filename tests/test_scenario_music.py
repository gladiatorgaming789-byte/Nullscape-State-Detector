import unittest

from nullscape_detector.scenario_music import ScenarioMusicManager
from nullscape_detector.log_parser import parse_level_value
from nullscape_detector.state_engine import StateEngine


class FakePlayer:
    def __init__(self):
        self.played = []
        self.loops = []
        self.stops = 0
        self.position = 0
        self.duration = 180_000
        self.seeks = []

    def position_ms(self):
        return self.position

    def duration_ms(self):
        return self.duration

    def seek(self, position):
        self.position = position
        self.seeks.append(position)

    def play(self, path, loop=True):
        self.played.append(path)
        self.loops.append(loop)

    def stop(self):
        self.stops += 1


def rule(rule_id="extreme-final", **overrides):
    value = {
        "id": rule_id,
        "name": "Extreme Final Stand",
        "audio_path": r"C:\Music\Find Your Spark.mp3",
        "enabled": True,
        "final_stand": "yes",
        "difficulty": "Extreme",
        "min_level": None,
        "max_level": None,
        "phase": "any",
        "stop_on_exit": True,
    }
    value.update(overrides)
    return value


class ScenarioMusicTests(unittest.TestCase):
    def test_state_engine_exposes_normalized_shared_level(self):
        engine = StateEngine()
        engine.update_level(28)
        self.assertEqual(engine.state.level, "Level 28")
        self.assertEqual(engine.state.level_number, 28)
        engine.update_level(None)
        self.assertIsNone(engine.state.level_number)
        engine.update_level(28)
        engine.expire_stale(now=engine.state.level_updated + 601)
        self.assertIsNone(engine.state.level_number)

    def test_collapse_timestamp_loops_regular_intro_and_collapse_tail(self):
        player = FakePlayer()
        configured = rule(collapse_time_ms=45_000)
        manager = ScenarioMusicManager([configured], player)
        manager.update(True, "Extreme", "Regular Round")
        self.assertEqual(player.seeks[-1], 0)
        player.position = 45_100
        manager.tick(now=1)
        self.assertEqual(player.seeks[-1], 0)
        manager.update(True, "Extreme", "Collapse")
        self.assertEqual(player.seeks[-1], 45_000)
        player.position = 179_950
        manager.tick(now=2)
        self.assertEqual(player.seeks[-1], 45_000)

    def test_plays_only_when_all_conditions_match_and_stops_on_exit(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule()], player)

        manager.update(False, "Extreme", "Collapse")
        manager.update(True, "Casual", "Collapse")
        self.assertEqual(player.played, [])

        manager.update(True, "extreme", "Collapse")
        self.assertEqual(player.played, [rule()["audio_path"]])
        self.assertEqual(manager.playing_rule_id, "extreme-final")
        self.assertEqual(player.loops, [True])

        # Repeated pixel/log updates must not restart the same track.
        manager.update(True, "Extreme", "Collapse")
        self.assertEqual(len(player.played), 1)

        manager.update(False, "Extreme", "Collapse")
        self.assertEqual(player.stops, 1)
        self.assertIsNone(manager.playing_rule_id)

    def test_rules_do_not_trigger_without_an_active_roblox_log(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule()], player)

        manager.update(True, "Extreme", None, connected=False)
        self.assertEqual(player.played, [])
        manager.update(True, "Extreme", None, connected=True)
        self.assertEqual(player.played, [rule()["audio_path"]])

    def test_any_phase_excludes_lobby_unless_explicitly_included(self):
        player = FakePlayer()
        configured = rule(final_stand="any", difficulty="", phase="any")
        manager = ScenarioMusicManager([configured], player)
        manager.update(False, None, "Lobby")
        self.assertEqual(player.played, [])
        explanation = manager.explain(False, False, None, "Lobby", None)
        self.assertTrue(any("Lobby excluded" in item for item in explanation[0]["failed"]))

        included = dict(configured, include_lobby=True)
        manager.set_rules([included])
        manager.update(False, None, "Lobby")
        self.assertEqual(player.played, [included["audio_path"]])

    def test_any_match_cannot_bypass_lobby_exclusion(self):
        player = FakePlayer()
        configured = rule(match_mode="any", final_stand="yes", difficulty="Extreme", phase="any")
        manager = ScenarioMusicManager([configured], player)
        manager.update(True, "Extreme", "Lobby")
        self.assertEqual(player.played, [])

    def test_explicit_lobby_phase_matches(self):
        player = FakePlayer()
        configured = rule(final_stand="any", difficulty="", phase="Lobby")
        manager = ScenarioMusicManager([configured], player)
        manager.update(False, None, "Lobby")
        self.assertEqual(player.played, [configured["audio_path"]])

    def test_phase_condition_and_rule_priority(self):
        player = FakePlayer()
        first = rule("regular", phase="Regular Round", audio_path="regular.wav")
        second = rule("collapse", phase="Collapse", audio_path="collapse.wav")
        manager = ScenarioMusicManager([first, second], player)

        manager.update(True, "Extreme", "Collapse")
        self.assertEqual(player.played, ["collapse.wav"])
        manager.update(True, "Extreme", "Regular Round")
        self.assertEqual(player.played, ["collapse.wav", "regular.wav"])
        self.assertEqual(player.loops, [True, True])

    def test_inclusive_minimum_and_maximum_level_bounds(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(min_level=30, max_level=45)], player)
        manager.update(True, "Extreme", None, level=29)
        self.assertEqual(player.played, [])
        manager.update(True, "Extreme", None, level=30)
        self.assertEqual(player.played, [rule()["audio_path"]])
        manager.update(True, "Extreme", None, level=45)
        self.assertEqual(len(player.played), 1)
        manager.update(True, "Extreme", None, level=46)
        self.assertEqual(player.stops, 1)

    def test_parse_level_value_accepts_display_formats_and_rejects_invalid_values(self):
        for value in (37, "37", "Level 37", " level: 37 ", "LEVEL #37"):
            self.assertEqual(parse_level_value(value), 37)
        for value in (None, True, 0, "Lobby", "Level unknown", "37x"):
            self.assertIsNone(parse_level_value(value))

    def test_level_diagnostic_shows_detected_level_and_inclusive_range(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(min_level=30, max_level=45)], player)
        explanation = manager.explain(True, False, "Extreme", None, 29)
        self.assertIn("Level range (detected 29; required 30–45)", explanation[0]["failed"])
        explanation = manager.explain(True, False, "Extreme", None, 30)
        self.assertIn("Level range (detected 30; required 30–45)", explanation[0]["passed"])
        explanation = manager.explain(True, False, "Extreme", None, 45)
        self.assertIn("Level range (detected 45; required 30–45)", explanation[0]["passed"])

    def test_level_condition_accepts_normalized_level_strings(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(min_level=30, max_level=45)], player)
        manager.update(True, "Extreme", None, level="Level 37")
        self.assertEqual(player.played, [rule()["audio_path"]])

    def test_level_bounds_support_open_ended_ranges_and_require_level(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(min_level=40)], player)
        manager.update(True, "Extreme", None, level=None)
        self.assertEqual(player.played, [])
        manager.update(True, "Extreme", None, level=40)
        self.assertEqual(len(player.played), 1)

        player2 = FakePlayer()
        manager2 = ScenarioMusicManager([rule(max_level=20)], player2)
        manager2.update(True, "Extreme", None, level=21)
        self.assertEqual(player2.played, [])
        manager2.update(True, "Extreme", None, level=20)
        self.assertEqual(len(player2.played), 1)

    def test_loop_setting_is_passed_to_the_audio_player(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(loop=False)], player)
        manager.update(True, "Extreme", None)
        self.assertEqual(player.loops, [False])

    def test_stop_on_exit_can_be_disabled(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(stop_on_exit=False)], player)

        manager.update(True, "Extreme", None)
        manager.update(False, "Extreme", None)

        self.assertEqual(player.played, [rule()["audio_path"]])
        self.assertEqual(player.stops, 0)

    def test_rule_changes_stop_old_track_and_re_evaluate(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        manager.set_rules([rule(audio_path="replacement.wav")])
        manager.update(True, "Extreme", None)

        self.assertEqual(player.stops, 1)
        self.assertEqual(player.played, [rule()["audio_path"], "replacement.wav"])

    def test_playback_error_is_reported_and_not_retried_each_poll(self):
        class FailingPlayer(FakePlayer):
            def play(self, path, loop=True):
                raise RuntimeError("device unavailable")

        messages = []
        player = FailingPlayer()
        manager = ScenarioMusicManager([rule()], player, messages.append)
        manager.update(True, "Extreme", None)
        manager.update(True, "Extreme", None)

        self.assertEqual(len(messages), 1)
        self.assertIn("device unavailable", messages[0])
        self.assertEqual(manager.playing_rule_id, None)


    def test_higher_priority_wins_when_multiple_rules_match(self):
        player = FakePlayer()
        low = rule("low", audio_path="low.wav", priority=1)
        high = rule("high", audio_path="high.wav", priority=20)
        manager = ScenarioMusicManager([low, high], player)
        manager.update(True, "Extreme", None)
        self.assertEqual(player.played, ["high.wav"])
        self.assertTrue(any(item["event"] == "conflict" for item in manager.history))

    def test_unchanged_conflict_is_not_logged_on_every_state_update(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([
            rule("one", audio_path="one.wav"),
            rule("two", audio_path="two.wav"),
        ], player)
        manager.update(True, "Extreme", "Collapse", level=10)
        manager.update(True, "Extreme", "Collapse", level=11)
        self.assertEqual(sum(item["event"] == "conflict" for item in manager.history), 1)
        self.assertEqual(player.played, ["one.wav"])

    def test_any_match_mode_allows_one_positive_condition_to_match(self):
        player = FakePlayer()
        configured = rule(match_mode="any", final_stand="yes", difficulty="Extreme")
        manager = ScenarioMusicManager([configured], player)
        manager.update(True, "Casual", None)
        self.assertEqual(player.played, [configured["audio_path"]])

    def test_exclusion_blocks_otherwise_matching_rule(self):
        player = FakePlayer()
        configured = rule(exclude_conditions={"difficulty": "Casual"})
        manager = ScenarioMusicManager([configured], player)
        manager.update(True, "Casual", None)
        self.assertEqual(player.played, [])
        explanation = manager.explain(True, True, "Casual", None, None)
        self.assertFalse(explanation[0]["matched"])
        self.assertIn("Excluded difficulty: Casual", explanation[0]["failed"])

    def test_manual_preview_uses_one_shot_playback_without_changing_rule_selection(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        selected = manager.playing_rule_id
        manager.preview("preview.wav")
        self.assertEqual(player.played, [rule()["audio_path"], "preview.wav"])
        self.assertEqual(player.loops, [True, False])
        self.assertEqual(manager.playing_rule_id, selected)
        self.assertEqual(manager.history[-1]["event"], "preview")

    def test_preview_uses_isolated_preview_channel_when_supported(self):
        class PreviewPlayer(FakePlayer):
            def __init__(self):
                super().__init__()
                self.previews = []
                self.preview_volumes = []
            def preview(self, path):
                self.previews.append(path)
            def set_preview_volume(self, value):
                self.preview_volumes.append(value)

        player = PreviewPlayer()
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        manager.preview("sample.wav")
        manager.set_preview_volume(1300)
        self.assertEqual(player.played, [rule()["audio_path"]])
        self.assertEqual(player.previews, ["sample.wav"])
        self.assertEqual(player.preview_volumes, [1000])
        self.assertEqual(manager.playing_rule_id, "extreme-final")

    def test_transport_controls_delegate_to_player_and_volume_is_clamped(self):
        class ControllablePlayer(FakePlayer):
            def __init__(self):
                super().__init__()
                self.pauses = 0
                self.resumes = 0
                self.volumes = []
            def pause(self):
                self.pauses += 1
            def resume(self):
                self.resumes += 1
            def set_volume(self, value):
                self.volumes.append(value)

        player = ControllablePlayer()
        manager = ScenarioMusicManager([], player)
        manager.pause()
        manager.resume()
        manager.set_volume(1400)
        self.assertEqual(player.pauses, 1)
        self.assertEqual(player.resumes, 1)
        self.assertEqual(player.volumes, [1000])

    def test_shutdown_uses_immediate_player_shutdown_when_available(self):
        class ShutdownPlayer(FakePlayer):
            def __init__(self):
                super().__init__()
                self.shutdowns = 0
            def shutdown(self):
                self.shutdowns += 1

        player = ShutdownPlayer()
        manager = ScenarioMusicManager([], player)
        manager.shutdown()
        self.assertEqual(player.shutdowns, 1)
        self.assertEqual(manager.history[-1]["event"], "shutdown")

    def test_interrupted_scenario_track_resumes_from_saved_position(self):
        class PositionPlayer(FakePlayer):
            def __init__(self):
                super().__init__()
                self.position = 0
                self.seeks = []
            def position_ms(self):
                return self.position
            def seek(self, value):
                self.seeks.append(value)
                self.position = value

        player = PositionPlayer()
        first = rule("first", audio_path="first.wav")
        second = rule("second", audio_path="second.wav", phase="Collapse", priority=10)
        manager = ScenarioMusicManager([first, second], player)
        manager.update(True, "Extreme", "Regular Round")
        player.position = 42_500
        manager.update(True, "Extreme", "Collapse")
        manager.update(True, "Extreme", "Regular Round")
        self.assertEqual(player.played, ["first.wav", "second.wav", "first.wav"])
        self.assertEqual(player.seeks, [42_500])

    def test_manual_stop_suppresses_same_scenario_until_scenario_changes(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        manager.stop()
        manager.update(True, "Extreme", None)
        self.assertEqual(len(player.played), 1)
        manager.update(True, "Extreme", "Collapse")
        self.assertEqual(len(player.played), 2)

    def test_explain_reports_missing_conditions_and_history_is_bounded(self):
        player = FakePlayer()
        manager = ScenarioMusicManager([rule(min_level=30)], player)
        explanation = manager.explain(True, True, "Extreme", None, None)
        self.assertFalse(explanation[0]["matched"])
        self.assertTrue(any("Level range (level unknown; required 30+)" in item for item in explanation[0]["failed"]))
        manager.update(True, "Extreme", None, level=30)
        self.assertEqual(manager.history[-1]["event"], "play")
        manager.HISTORY_LIMIT = 2
        manager._record("test", "one")
        manager._record("test", "two")
        manager._record("test", "three")
        self.assertEqual(len(manager.history), 2)


class PlaybackHealthTests(unittest.TestCase):
    def test_recovery_and_manual_stop(self):
        class Flaky(FakePlayer):
            def __init__(self):
                super().__init__()
                self.fail = True
            def play(self, path, loop=True):
                if self.fail:
                    raise RuntimeError("temporary")
                super().play(path, loop)
        player = Flaky()
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        self.assertEqual(manager.playback_state, "Retry pending")
        player.fail = False
        manager.tick(now=manager._retry_at + 1)
        self.assertEqual(manager.playback_state, "Playing")
        manager.stop()
        manager.tick(now=10**12)
        self.assertEqual(manager.playback_state, "Stopped")

    def test_finished_non_loop_does_not_restart(self):
        player = FakePlayer()
        player.playback_mode = lambda: "stopped"
        manager = ScenarioMusicManager([rule(loop=False)], player)
        manager.update(True, "Extreme", None)
        manager.tick(now=100)
        self.assertEqual(manager.playback_state, "Finished")
        manager.update(True, "Extreme", None)
        self.assertEqual(len(player.played), 1)

    def test_retry_cancelled_on_scenario_change(self):
        player = FakePlayer()
        def fail(*args, **kwargs):
            raise RuntimeError("unavailable")
        player.play = fail
        manager = ScenarioMusicManager([rule()], player)
        manager.update(True, "Extreme", None)
        manager.update(True, "Extreme", None, connected=False)
        manager.tick(now=10**12)
        self.assertIsNone(manager._retry_at)


if __name__ == "__main__":
    unittest.main()
