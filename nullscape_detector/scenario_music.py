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
    """Priority-based scenario rules with explanations and a bounded playback audit."""
    HISTORY_LIMIT = 200

    def __init__(self, rules: list[dict], player: AudioPlayer, on_status: Callable[[str], None] | None = None) -> None:
        self.rules = [dict(rule) for rule in rules]
        self.player = player
        self.on_status = on_status
        self._last_signature = None
        self._matched_rule_id = None
        self._playing_rule_id = None
        self._lock = threading.RLock()
        self.history: list[dict] = []
        self._last_conflict_ids: tuple[str, ...] = ()

    @property
    def playing_rule_id(self):
        return self._playing_rule_id

    def _record(self, event: str, message: str, rule_id: str | None = None) -> None:
        import datetime
        self.history.append({"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                             "event": event, "message": message, "rule_id": rule_id})
        del self.history[:-self.HISTORY_LIMIT]

    @staticmethod
    def _condition_results(rule, connected, in_final_stand, difficulty, phase, level, encounter, fight):
        checks = []
        if rule.get("final_stand", "any") != "any":
            checks.append(("Final Stand", in_final_stand == (rule["final_stand"] == "yes")))
        if str(rule.get("difficulty", "")).strip():
            wanted = str(rule["difficulty"]).strip()
            checks.append((f"Difficulty = {wanted}", (difficulty or "").casefold() == wanted.casefold()))
        if rule.get("phase", "any") != "any":
            checks.append((f"Phase = {rule['phase']}", phase == rule["phase"]))
        if rule.get("min_level") is not None or rule.get("max_level") is not None:
            ok = level is not None
            if rule.get("min_level") is not None:
                ok = ok and level >= rule["min_level"]
            if rule.get("max_level") is not None:
                ok = ok and level <= rule["max_level"]
            checks.append(("Level range", bool(ok)))
        if rule.get("celestial_encounter") is not None:
            checks.append((f"Celestial encounter = {rule['celestial_encounter']}", encounter == rule["celestial_encounter"]))
        if rule.get("celestial_fight", "any") != "any":
            checks.append(("Celestial fight", fight == (rule["celestial_fight"] == "yes")))

        results = [ok for _, ok in checks]
        mode = rule.get("match_mode", "all")
        condition_match = (any(results) if mode == "any" else all(results)) if results else True
        passed = [name for name, ok in checks if ok]
        failed = [name for name, ok in checks if not ok]

        exclusions = rule.get("exclude_conditions", {})
        if not isinstance(exclusions, dict):
            exclusions = {}
        excluded = []
        ex_final = exclusions.get("final_stand")
        if ex_final in ("yes", "no") and in_final_stand == (ex_final == "yes"):
            excluded.append("Excluded by Final Stand condition")
        ex_difficulty = exclusions.get("difficulty")
        if isinstance(ex_difficulty, str) and ex_difficulty.strip() and (difficulty or "").casefold() == ex_difficulty.strip().casefold():
            excluded.append(f"Excluded difficulty: {ex_difficulty.strip()}")
        ex_phase = exclusions.get("phase")
        if isinstance(ex_phase, str) and ex_phase != "any" and phase == ex_phase:
            excluded.append(f"Excluded phase: {ex_phase}")
        ex_encounter = exclusions.get("celestial_encounter")
        if type(ex_encounter) is int and encounter == ex_encounter:
            excluded.append(f"Excluded Celestial encounter: {ex_encounter}")
        ex_fight = exclusions.get("celestial_fight")
        if ex_fight in ("yes", "no") and fight == (ex_fight == "yes"):
            excluded.append("Excluded Celestial fight state")

        if not connected:
            failed.append("Roblox is disconnected")
        if rule.get("enabled", True) is False:
            failed.append("Rule is disabled")
        if not str(rule.get("audio_path", "")).strip():
            failed.append("No audio file configured")
        failed.extend(excluded)
        matched = bool(connected and rule.get("enabled", True) and str(rule.get("audio_path", "")).strip()
                       and condition_match and not excluded)
        return matched, passed, failed

    @classmethod
    def _matches(cls, rule, connected, in_final_stand, difficulty, phase, level, encounter=None, fight=False):
        return cls._condition_results(rule, connected, in_final_stand, difficulty, phase, level, encounter, fight)[0]

    def explain(self, connected, in_final_stand, difficulty, phase, level, encounter=None, fight=False, rule_id=None):
        result = []
        for order, rule in enumerate(self.rules):
            if rule_id is not None and str(rule.get("id")) != str(rule_id):
                continue
            matched, passed, failed = self._condition_results(rule, connected, in_final_stand,
                                                               difficulty, phase, level, encounter, fight)
            try:
                priority = int(rule.get("priority", 0))
            except (TypeError, ValueError):
                priority = 0
            result.append({"id": str(rule.get("id", "")), "name": rule.get("name", "Unnamed"),
                           "priority": priority, "matched": matched, "passed": passed,
                           "failed": failed, "order": order})
        return result

    def set_rules(self, rules):
        with self._lock:
            try:
                self.player.stop()
            except Exception as exc:
                self._notify(f"Could not stop previous scenario track: {exc}")
            self._playing_rule_id = None
            self.rules = [dict(rule) for rule in rules]
            self._matched_rule_id = None
            self._last_signature = None
            self._last_conflict_ids = ()
            self._record("rules", "Music rules updated")
            self._notify("Rules updated · waiting for a matching scenario")

    def update(self, in_final_stand, difficulty, phase, connected=True, level=None, encounter=None, fight=False):
        signature = (bool(connected), bool(in_final_stand), difficulty, phase, level, encounter, bool(fight))
        with self._lock:
            if signature == self._last_signature:
                return
            self._last_signature = signature
            explanations = self.explain(*signature)
            matches = sorted((item for item in explanations if item["matched"]),
                             key=lambda item: (-item["priority"], item["order"]))
            selected = matches[0] if matches else None
            match = next((r for r in self.rules if selected and str(r.get("id")) == selected["id"]), None)
            next_id = str(match.get("id")) if match else None
            conflict_ids = tuple(item["id"] for item in matches) if len(matches) > 1 else ()
            if conflict_ids and conflict_ids != self._last_conflict_ids:
                names = ", ".join(item["name"] for item in matches)
                message = f"{len(matches)} rules matched; priority selected {matches[0]['name']}. Matches: {names}"
                self._record("conflict", message, next_id)
                self._notify(message)
            self._last_conflict_ids = conflict_ids
            if next_id == self._matched_rule_id:
                return
            previous = next((r for r in self.rules if str(r.get("id")) == self._matched_rule_id), None)
            self._matched_rule_id = next_id
            if match is not None:
                try:
                    self.player.play(str(match["audio_path"]), loop=bool(match.get("loop", True)))
                except Exception as exc:
                    self._playing_rule_id = None
                    self._record("error", str(exc), next_id)
                    self._notify(f"Music rule '{match.get('name', 'Unnamed')}' failed: {exc}")
                    return
                self._playing_rule_id = next_id
                message = f"Playing: {match.get('name') or Path(match['audio_path']).name}"
                self._record("play", message, next_id)
                if len(matches) <= 1:
                    self._notify(message)
            elif previous and previous.get("stop_on_exit", True):
                try:
                    self.player.stop()
                    self._playing_rule_id = None
                    self._record("stop", "Scenario ended · music stopped", str(previous.get("id")))
                    self._notify("Scenario ended · music stopped")
                except Exception as exc:
                    self._record("error", f"Could not stop scenario music: {exc}", str(previous.get("id")))
                    self._notify(f"Could not stop scenario music: {exc}")

    def stop(self):
        with self._lock:
            try:
                self.player.stop()
            finally:
                self._playing_rule_id = None
                self._matched_rule_id = None
                self._last_signature = None
                self._record("stop", "Playback stopped")
                self._notify("Playback stopped")

    def _notify(self, message):
        if self.on_status:
            self.on_status(message)
