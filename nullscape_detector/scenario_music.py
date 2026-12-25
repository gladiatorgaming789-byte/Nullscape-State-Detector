from __future__ import annotations

import ctypes
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Callable, Protocol

from .config import PHASES


class AudioPlayer(Protocol):
    def play(self, path: str, loop: bool = True) -> None: ...
    def stop(self) -> None: ...


class MusicPlaybackError(RuntimeError):
    pass


class WindowsMciPlayer:
    """Windows MCI player with cancellable fades and basic transport controls."""

    def __init__(self, fade_ms: int = 500, fade_steps: int = 10, volume: int = 700) -> None:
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
        self.fade_ms = max(0, min(5000, int(fade_ms)))
        self.fade_steps = max(2, min(50, int(fade_steps)))
        self._target_volume = self._clamp_volume(volume)
        self._fade_token = 0
        self._paused = False

    @staticmethod
    def _clamp_volume(value: int) -> int:
        if isinstance(value, bool):
            raise ValueError("Volume must be an integer from 0 to 1000.")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("Volume must be an integer from 0 to 1000.") from None
        return max(0, min(1000, value))

    def _send(self, command: str, result_buffer=None) -> str:
        error = int(self._winmm.mciSendStringW(command, result_buffer, 512 if result_buffer is not None else 0, None))
        if error:
            buffer = ctypes.create_unicode_buffer(512)
            if not self._winmm.mciGetErrorStringW(error, buffer, len(buffer)):
                detail = f"MCI error {error}"
            else:
                detail = buffer.value or f"MCI error {error}"
            raise MusicPlaybackError(detail)
        return result_buffer.value if result_buffer is not None else ""

    def _query_locked(self, command: str) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        self._send(command, buffer)
        return buffer.value.strip()

    def _close_locked(self) -> None:
        if self._opened:
            try:
                self._send(f"close {self._alias}")
            finally:
                self._opened = False
                self._paused = False

    def _fade_worker(self, token: int, target: int, close_when_done: bool = False) -> None:
        steps = self.fade_steps if self.fade_ms else 1
        delay = self.fade_ms / 1000 / steps if steps else 0
        try:
            for step in range(1, steps + 1):
                if delay:
                    time.sleep(delay)
                value = round(target * step / steps)
                with self._lock:
                    if token != self._fade_token or not self._opened:
                        return
                    self._send(f"setaudio {self._alias} volume to {value}")
            if close_when_done:
                with self._lock:
                    if token == self._fade_token and self._opened:
                        try:
                            self._send(f"stop {self._alias}")
                        finally:
                            self._close_locked()
        except MusicPlaybackError:
            # A device can disappear while a fade is running. The next explicit
            # transport action will surface a useful error if the device remains unavailable.
            return

    def _begin_fade_locked(self, target: int, close_when_done: bool = False) -> None:
        self._fade_token += 1
        token = self._fade_token
        worker = threading.Thread(
            target=self._fade_worker,
            args=(token, target, close_when_done),
            name="NullscapeMusicFade",
            daemon=True,
        )
        worker.start()

    def play(self, path: str, loop: bool = True) -> None:
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise MusicPlaybackError(f"Audio file not found: {candidate}")
        suffix = candidate.suffix.casefold()
        if suffix not in {".mp3", ".wav"}:
            raise MusicPlaybackError("Choose an MP3 or WAV audio file.")
        resolved = str(candidate.resolve())
        if '"' in resolved:
            raise MusicPlaybackError("The audio file path contains an unsupported quotation mark.")
        device_type = "mpegvideo" if suffix == ".mp3" else "waveaudio"
        with self._lock:
            self._fade_token += 1
            if self._opened:
                try:
                    self._send(f"stop {self._alias}")
                except MusicPlaybackError:
                    pass
                self._close_locked()
            self._send(f'open "{resolved}" type {device_type} alias {self._alias}')
            self._opened = True
            self._paused = False
            try:
                self._send(f"setaudio {self._alias} volume to 0")
                self._send(f"play {self._alias}" + (" repeat" if loop else ""))
                self._begin_fade_locked(self._target_volume)
            except Exception:
                self._close_locked()
                raise

    def stop(self) -> None:
        with self._lock:
            if not self._opened:
                return
            self._paused = False
            if self.fade_ms:
                self._begin_fade_locked(0, close_when_done=True)
            else:
                try:
                    self._send(f"stop {self._alias}")
                finally:
                    self._close_locked()

    def shutdown(self) -> None:
        """Stop immediately and invalidate all pending fade workers."""
        with self._lock:
            self._fade_token += 1
            if not self._opened:
                return
            try:
                self._send(f"stop {self._alias}")
            finally:
                self._close_locked()

    def pause(self) -> None:
        with self._lock:
            if self._opened and not self._paused:
                self._send(f"pause {self._alias}")
                self._paused = True

    def resume(self) -> None:
        with self._lock:
            if self._opened and self._paused:
                self._send(f"resume {self._alias}")
                self._paused = False

    def set_volume(self, value: int) -> None:
        value = self._clamp_volume(value)
        with self._lock:
            self._target_volume = value
            if self._opened:
                # Restarting the fade from the current track's output avoids
                # stale fade workers overwriting a newer slider value.
                self._begin_fade_locked(value)

    def position_ms(self) -> int | None:
        with self._lock:
            if not self._opened:
                return None
            try:
                return max(0, int(self._query_locked(f"status {self._alias} position")))
            except (ValueError, MusicPlaybackError):
                return None

    def duration_ms(self) -> int | None:
        with self._lock:
            if not self._opened:
                return None
            try:
                return max(0, int(self._query_locked(f"status {self._alias} length")))
            except (ValueError, MusicPlaybackError):
                return None

    def seek(self, position_ms: int) -> None:
        if isinstance(position_ms, bool):
            raise ValueError("Position must be a non-negative integer.")
        try:
            position_ms = int(position_ms)
        except (TypeError, ValueError):
            raise ValueError("Position must be a non-negative integer.") from None
        if position_ms < 0:
            raise ValueError("Position must be a non-negative integer.")
        with self._lock:
            if self._opened:
                duration = self.duration_ms()
                if duration is not None:
                    position_ms = min(position_ms, duration)
                self._send(f"seek {self._alias} to {position_ms}")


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
        self._manual_stop_signature = None
        self._saved_positions_ms: dict[str, int] = {}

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
            self._manual_stop_signature = None
            self._saved_positions_ms.clear()
            self._record("rules", "Music rules updated")
            self._notify("Rules updated · waiting for a matching scenario")

    def update(self, in_final_stand, difficulty, phase, connected=True, level=None, encounter=None, fight=False):
        signature = (bool(connected), bool(in_final_stand), difficulty, phase, level, encounter, bool(fight))
        with self._lock:
            if signature == self._manual_stop_signature:
                return
            if signature != self._manual_stop_signature:
                self._manual_stop_signature = None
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
            # Save the outgoing track position before replacing the single MCI stream.
            if self._playing_rule_id:
                position_reader = getattr(self.player, "position_ms", None)
                if callable(position_reader):
                    try:
                        position = position_reader()
                        if isinstance(position, int) and not isinstance(position, bool) and position > 0:
                            self._saved_positions_ms[self._playing_rule_id] = position
                            if len(self._saved_positions_ms) > 50:
                                self._saved_positions_ms.pop(next(iter(self._saved_positions_ms)), None)
                    except Exception:
                        pass
            self._matched_rule_id = next_id
            if match is not None:
                try:
                    self.player.play(str(match["audio_path"]), loop=bool(match.get("loop", True)))
                    resume_position = self._saved_positions_ms.pop(next_id, None)
                    seeker = getattr(self.player, "seek", None)
                    if resume_position is not None and resume_position > 0 and callable(seeker):
                        seeker(resume_position)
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

    def preview(self, path: str) -> None:
        with self._lock:
            try:
                self.player.play(str(path), loop=False)
            except Exception as exc:
                self._record("error", f"Preview failed: {exc}")
                self._notify(f"Preview failed: {exc}")
                raise
            self._record("preview", f"Previewing: {Path(path).name}")
            self._notify(f"Previewing: {Path(path).name}")

    def pause(self) -> None:
        with self._lock:
            action = getattr(self.player, "pause", None)
            if not callable(action):
                raise MusicPlaybackError("Pause is not supported by the active audio player.")
            action()
            self._record("pause", "Playback paused")
            self._notify("Playback paused")

    def resume(self) -> None:
        with self._lock:
            action = getattr(self.player, "resume", None)
            if not callable(action):
                raise MusicPlaybackError("Resume is not supported by the active audio player.")
            action()
            self._record("resume", "Playback resumed")
            self._notify("Playback resumed")

    def set_volume(self, value: int) -> None:
        value = WindowsMciPlayer._clamp_volume(value)
        with self._lock:
            action = getattr(self.player, "set_volume", None)
            if not callable(action):
                raise MusicPlaybackError("Volume control is not supported by the active audio player.")
            action(value)

    def stop(self):
        with self._lock:
            try:
                self.player.stop()
            finally:
                self._playing_rule_id = None
                self._matched_rule_id = None
                self._manual_stop_signature = self._last_signature
                self._record("stop", "Playback stopped manually")
                self._notify("Playback stopped manually")

    def shutdown(self) -> None:
        with self._lock:
            action = getattr(self.player, "shutdown", None)
            try:
                (action if callable(action) else self.player.stop)()
            finally:
                self._playing_rule_id = None
                self._matched_rule_id = None
                self._last_signature = None
                self._manual_stop_signature = None
                self._record("shutdown", "Playback shut down")

    def _notify(self, message):
        if self.on_status:
            self.on_status(message)
