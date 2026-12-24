import unittest

from nullscape_detector.scenario_music import ScenarioMusicManager


class FakePlayer:
    def __init__(self):
        self.played = []
        self.loops = []
        self.stops = 0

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


if __name__ == "__main__":
    unittest.main()
