import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from nullscape_detector.scenario_music import JustPlaybackPlayer, MusicPlaybackError


class FakePlayback:
    instances = []

    def __init__(self):
        self.path = None
        self.active = False
        self.playing = False
        self.paused = False
        self.curr_pos = 0.0
        self.duration = 123.5
        self.volume = 1.0
        self.loop = False
        self.closed = False
        self.seek_calls = []
        self.__class__.instances.append(self)

    def load_file(self, path):
        self.path = path

    def loop_at_end(self, enabled):
        self.loop = enabled

    def set_volume(self, value):
        self.volume = value

    def play(self):
        self.active = True
        self.playing = True
        self.paused = False

    def pause(self):
        self.paused = True
        self.playing = False

    def resume(self):
        self.paused = False
        self.playing = True

    def stop(self):
        self.active = False
        self.playing = False
        self.paused = False

    def seek(self, seconds):
        self.seek_calls.append(seconds)
        self.curr_pos = seconds

    def close(self):
        self.closed = True
        self.active = False
        self.playing = False


class JustPlaybackPlayerTests(unittest.TestCase):
    def setUp(self):
        FakePlayback.instances = []
        self.fake_module = types.ModuleType("just_playback")
        self.fake_module.Playback = FakePlayback
        self.module_patch = patch.dict(sys.modules, {"just_playback": self.fake_module})
        self.module_patch.start()
        self.temp = tempfile.TemporaryDirectory()
        self.audio = Path(self.temp.name) / "sample.mp3"
        self.audio.write_bytes(b"fake audio")
        self.player = JustPlaybackPlayer(fade_ms=0, volume=650, preview_volume=400)

    def tearDown(self):
        self.player.shutdown()
        self.module_patch.stop()
        self.temp.cleanup()

    def wait_for_fades(self):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if all(stream.get("volume") in (0, 400, 650) for stream in self.player._streams.values()):
                # Let daemon fade workers finish their final bookkeeping.
                time.sleep(0.01)
                return
            time.sleep(0.005)

    def test_mp3_is_loaded_and_automatic_track_loops(self):
        self.player.play(str(self.audio), loop=True)
        self.wait_for_fades()
        playback = FakePlayback.instances[-1]
        self.assertEqual(playback.path, str(self.audio.resolve()))
        self.assertTrue(playback.loop)
        self.assertTrue(playback.playing)
        self.assertEqual(self.player.playback_mode(), "playing")

    def test_preview_uses_separate_deck_and_does_not_replace_auto_track(self):
        self.player.play(str(self.audio), loop=True)
        self.player.preview(str(self.audio))
        self.assertEqual(len(FakePlayback.instances), 2)
        self.assertEqual(self.player._active_auto, "auto_a")
        self.assertTrue(self.player._streams["preview"]["playback"].active)

    def test_pause_resume_volume_and_seek(self):
        self.player.play(str(self.audio))
        playback = FakePlayback.instances[-1]
        self.player.pause()
        self.assertTrue(playback.paused)
        self.assertEqual(self.player.playback_mode(), "paused")
        self.player.resume()
        self.assertTrue(playback.playing)
        self.player.seek(42_500)
        self.assertEqual(playback.seek_calls[-1], 42.5)
        self.assertEqual(self.player.position_ms(), 42_500)
        self.assertEqual(self.player.duration_ms(), 123_500)
        self.player.set_volume(250)
        deadline = time.monotonic() + 1
        while playback.volume != 0.25 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(playback.volume, 0.25)

    def test_seek_clamps_to_duration_and_rejects_invalid_values(self):
        self.player.play(str(self.audio))
        playback = FakePlayback.instances[-1]
        self.player.seek(999_999)
        self.assertEqual(playback.seek_calls[-1], 123.5)
        with self.assertRaises(ValueError):
            self.player.seek(-1)
        with self.assertRaises(ValueError):
            self.player.seek(True)

    def test_replacing_track_closes_outgoing_deck(self):
        self.player.play(str(self.audio))
        outgoing = FakePlayback.instances[-1]
        self.player.play(str(self.audio))
        deadline = time.monotonic() + 1
        while not outgoing.closed and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(outgoing.closed)
        self.assertEqual(self.player._active_auto, "auto_b")

    def test_stop_preview_and_shutdown_release_native_resources(self):
        self.player.preview(str(self.audio))
        preview = self.player._streams["preview"]["playback"]
        self.player.stop_preview()
        self.assertTrue(preview.closed)
        self.player.play(str(self.audio))
        automatic = self.player._streams["auto_a"]["playback"]
        self.player.shutdown()
        self.assertTrue(automatic.closed)

    def test_missing_audio_file_is_reported(self):
        with self.assertRaises(MusicPlaybackError):
            self.player.play(str(Path(self.temp.name) / "missing.mp3"))


if __name__ == "__main__":
    unittest.main()
