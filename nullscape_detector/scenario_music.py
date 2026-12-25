from __future__ import annotations

import ctypes
import os
from pathlib import Path
import threading
import uuid
from typing import Callable, Protocol

from .config import PHASES


class AudioPlayer(Protocol):
    def play(self, path: str, loop: bool = True) -> None: ...
    def stop(self) -> None: ...


class MusicPlaybackError(RuntimeError):
    pass


class WindowsMciPlayer:
    """Small Windows MCI player for user-selected local MP3 and WAV files."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise MusicPlaybackError("Automatic music playback is currently supported on Windows only.")
        self._winmm = ctypes.WinDLL("winmm")
        self._winmm.mciSendStringW.argtypes = (
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p
        )
        self._winmm.mciSendStringW.restype = ctypes.c_uint
        self._winmm.mciGetErrorStringW.argtypes = (ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint)
        self._winmm.mciGetErrorStringW.restype = ctypes.c_int
        self._alias = "nullscape_music_" + uuid.uuid4().hex[:10]
        self._opened = False
        self._lock = threading.RLock()

    def _send(self, command: str) -> None:
        error = int(self._winmm.mciSendStringW(command, None, 0, None))
        if error:
            buffer = ctypes.create_unicode_buffer(512)
            if not self._winmm.mciGetErrorStringW(error, buffer, len(buffer)):
                detail = f"MCI error {error}"
            else:
                detail = buffer.value or f"MCI error {error}"
            raise MusicPlaybackError(detail)

    def _close_locked(self) -> None:
        if self._opened:
            self._send(f"close {self._alias}")
            self._opened = False

    def play(self, path: str, loop: bool = True) -> None:
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise MusicPlaybackError(f"Audio file not found: {candidate}")
        suffix = candidate.suffix.casefold()
        if suffix not in {".mp3", ".wav"}:
            raise MusicPlaybackError("Choose an MP3 or WAV audio file.")
        # MCI command strings use quotes; reject paths that could break the command.
        resolved = str(candidate.resolve())
        if '"' in resolved:
            raise MusicPlaybackError("The audio file path contains an unsupported quotation mark.")
        device_type = "mpegvideo" if suffix == ".mp3" else "waveaudio"
        with self._lock:
            if self._opened:
                try:
                    self._send(f"stop {self._alias}")
                except MusicPlaybackError:
                    pass
            self._close_locked()
            self._send(f'open "{resolved}" type {device_type} alias {self._alias}')
            self._opened = True
            try:
                self._send(f"play {self._alias}" + (" repeat" if loop else ""))
            except Exception:
                self._close_locked()
                raise

    def stop(self) -> None:
        with self._lock:
            if not self._opened:
                return
            try:
                self._send(f"stop {self._alias}")
            finally:
                self._close_locked()


class ScenarioMusicManager:
    """Evaluate configured rules and start tracks only on scenario entry."""

    def __init__(
        self,
        rules: list[dict],
        player: AudioPlayer,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self.rules = [dict(rule) for rule in rules]
        self.player = player
        self.on_status = on_status
        self._last_signature: tuple | None = None
        self._matched_rule_id: str | None = None
        self._playing_rule_id: str | None = None
        self._lock = threading.RLock()

    @property
    def playing_rule_id(self) -> str | None:
        return self._playing_rule_id

    def set_rules(self, rules: list[dict]) -> None:
        with self._lock:
            try:
                self.player.stop()
            except Exception as exc:
                self._notify(f"Could not stop previous scenario track: {exc}")
            self._playing_rule_id = None
            self.rules = [dict(rule) for rule in rules]
            self._matched_rule_id = None
            self._last_signature = None
            self._notify("Rules updated · waiting for a matching scenario")

    @staticmethod
    def _matches(rule: dict, connected: bool, in_final_stand: bool, difficulty: str | None, phase: str | None, level: int | None, encounter: int | None = None, fight: bool = False) -> bool:
        if not connected or not rule.get("enabled", True):
            return False
        final_stand = rule.get("final_stand", "any")
        if final_stand == "yes" and not in_final_stand:
            return False
        if final_stand == "no" and in_final_stand:
            return False
        wanted_encounter = rule.get("celestial_encounter")
        if wanted_encounter is not None and encounter != wanted_encounter:
            return False
        wanted_fight = rule.get("celestial_fight", "any")
        if wanted_fight == "yes" and not fight:
            return False
        if wanted_fight == "no" and fight:
            return False
        wanted_difficulty = str(rule.get("difficulty", "")).strip()
        if wanted_difficulty and (difficulty or "").casefold() != wanted_difficulty.casefold():
            return False
        wanted_phase = rule.get("phase", "any")
        if wanted_phase != "any" and phase != wanted_phase:
            return False
        minimum = rule.get("min_level")
        maximum = rule.get("max_level")
        if minimum is not None or maximum is not None:
            if level is None:
                return False
            if minimum is not None and level < minimum:
                return False
            if maximum is not None and level > maximum:
                return False
        return bool(str(rule.get("audio_path", "")).strip())

    def update(
        self,
        in_final_stand: bool,
        difficulty: str | None,
        phase: str | None,
        connected: bool = True,
        level: int | None = None,
        encounter: int | None = None,
        fight: bool = False,
    ) -> None:
        signature = (bool(connected), bool(in_final_stand), difficulty, phase, level, encounter, bool(fight))
        with self._lock:
            if signature == self._last_signature:
                return
            self._last_signature = signature
            match = next(
                (rule for rule in self.rules if self._matches(rule, *signature)),
                None,
            )
            next_id = str(match.get("id")) if match else None
            if next_id == self._matched_rule_id:
                return
            previous = next(
                (rule for rule in self.rules if str(rule.get("id")) == self._matched_rule_id),
                None,
            )
            self._matched_rule_id = next_id
            if match is not None:
                try:
                    self.player.play(str(match["audio_path"]), loop=bool(match.get("loop", True)))
                except Exception as exc:
                    self._playing_rule_id = None
                    self._notify(f"Music rule '{match.get('name', 'Unnamed')}' failed: {exc}")
                    return
                self._playing_rule_id = next_id
                self._notify(f"Playing: {match.get('name') or Path(match['audio_path']).name}")
            elif previous and previous.get("stop_on_exit", True):
                try:
                    self.player.stop()
                    self._playing_rule_id = None
                    self._notify("Scenario ended · music stopped")
                except Exception as exc:
                    self._notify(f"Could not stop scenario music: {exc}")

    def stop(self) -> None:
        with self._lock:
            try:
                self.player.stop()
            finally:
                self._playing_rule_id = None
                self._matched_rule_id = None
                self._last_signature = None
                self._notify("Playback stopped")

    def _notify(self, message: str) -> None:
        if self.on_status:
            self.on_status(message)
