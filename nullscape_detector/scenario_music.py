from __future__ import annotations

import ctypes
import os
from pathlib import Path
import threading
import time
import uuid
import logging
import hashlib
import shutil
import subprocess
import tempfile
from typing import Callable, Protocol

from .config import PHASES


class AudioPlayer(Protocol):
    def play(self, path: str, loop: bool = True) -> None: ...
    def stop(self) -> None: ...


class MusicPlaybackError(RuntimeError):
    pass


class WindowsMciPlayer:
    """Dual automatic decks for crossfades plus an isolated preview deck."""
    def __init__(self, fade_ms=1200, fade_steps=12, volume=700, preview_volume=500, audio_fallback="disabled", vlc_path=""):
        if os.name != "nt":
            raise MusicPlaybackError("Automatic music playback is currently supported on Windows only.")
        self._winmm = ctypes.WinDLL("winmm")
        self._winmm.mciSendStringW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p)
        self._winmm.mciSendStringW.restype = ctypes.c_uint
        self._winmm.mciGetErrorStringW.argtypes = (ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint)
        self._winmm.mciGetErrorStringW.restype = ctypes.c_int
        self._lock = threading.RLock()
        self.fade_ms = max(0, min(5000, int(fade_ms)))
        self.fade_steps = max(2, min(50, int(fade_steps)))
        self._target_volume = self._clamp_volume(volume)
        self._preview_volume = self._clamp_volume(preview_volume)
        self._streams = {key: self._new_stream(key) for key in ("auto_a", "auto_b", "preview")}
        self._active_auto = None
        self._paused = False
        self._closed = False
        self.audio_fallback = audio_fallback if audio_fallback in ("disabled", "vlc") else "disabled"
        self.vlc_path = str(vlc_path or "").strip()

    def _new_stream(self, key):
        return {"alias": "ns" + uuid.uuid4().hex[:6],
                "opened": False, "paused": False, "token": 0, "path": None, "volume": 0, "external_process": None, "external": False}

    @staticmethod
    def _clamp_volume(value):
        if isinstance(value, bool):
            raise ValueError("Volume must be an integer from 0 to 1000.")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("Volume must be an integer from 0 to 1000.") from None
        return max(0, min(1000, value))

    def _send(self, command, result_buffer=None):
        error = int(self._winmm.mciSendStringW(command, result_buffer, 512 if result_buffer is not None else 0, None))
        if error:
            buffer = ctypes.create_unicode_buffer(512)
            detail = buffer.value if self._winmm.mciGetErrorStringW(error, buffer, len(buffer)) else ""
            raise MusicPlaybackError(f"{detail or 'MCI error'} (code {error}; command: {command})")
        return result_buffer.value if result_buffer is not None else ""

    def _close_stream_locked(self, stream):
        stream["token"] += 1
        if stream["opened"]:
            process = stream.get("external_process")
            if process is not None:
                try:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                except OSError:
                    logging.exception("Could not stop external VLC playback")
            elif not stream.get("external"):
                for command in (f"stop {stream['alias']}", f"close {stream['alias']}"):
                    try:
                        self._send(command)
                    except MusicPlaybackError:
                        pass
            stream.update(opened=False, paused=False, path=None, external=False, external_process=None)

    def _pcm_fallback(self, source):
        """Decode MP3 to a cached PCM WAV when Windows MPEG MCI fails."""
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise MusicPlaybackError("MP3 fallback requires ffmpeg on PATH.")
        stat = source.stat()
        key = hashlib.sha256(f"{source.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()
        folder = Path(tempfile.gettempdir()) / "NullscapeStateDetector" / "pcm"
        folder.mkdir(parents=True, exist_ok=True)
        folder = folder / key
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "audio.wav"
        if target.is_file() and target.stat().st_size > 44:
            return target
        temp = folder / (uuid.uuid4().hex[:8] + ".wav")
        try:
            result = subprocess.run(
                [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(source.resolve()),
                 "-vn", "-acodec", "pcm_s16le", "-ar", "44100", "-ac", "2", str(temp)],
                capture_output=True, text=True, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode or not temp.exists() or temp.stat().st_size <= 44:
                raise MusicPlaybackError("FFmpeg conversion failed: " + result.stderr[-1000:])
            os.replace(temp, target)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MusicPlaybackError(f"FFmpeg conversion failed: {exc}") from exc
        finally:
            temp.unlink(missing_ok=True)
        return target

    def _open_stream_locked(self, stream, path, loop, initial_volume):
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise MusicPlaybackError(f"Audio file not found: {candidate}")
        suffix = candidate.suffix.casefold()
        if suffix not in {".mp3", ".wav"}:
            raise MusicPlaybackError("Choose an MP3 or WAV audio file.")
        resolved = str(candidate.resolve())
        if '"' in resolved:
            raise MusicPlaybackError("The audio file path contains an unsupported quotation mark.")
        self._close_stream_locked(stream)
        alias = stream["alias"]
        # Let Windows select the registered device first; some installations
        # cannot initialize the explicitly requested MPEG device.
        errors = []
        for device in (None, "mpegvideo" if suffix == ".mp3" else "waveaudio"):
            try:
                kind = f" type {device}" if device else ""
                self._send(f'open "{resolved}"{kind} alias {alias}')
                break
            except MusicPlaybackError as exc:
                errors.append(str(exc))
        else:
            fallback_error = None
            if suffix == ".mp3":
                try:
                    wav = self._pcm_fallback(candidate)
                    self._send(f'open "{wav}" type waveaudio alias {alias}')
                except (MusicPlaybackError, OSError) as exc:
                    fallback_error = exc
            else:
                fallback_error = MusicPlaybackError("Windows MCI could not open the WAV file.")
            if fallback_error is not None:
                if self.audio_fallback != "vlc":
                    raise MusicPlaybackError("Could not open MP3 or PCM fallback. " + " | ".join(errors) + f" | {fallback_error}") from fallback_error
                exc = fallback_error
                executable = self.vlc_path or shutil.which("vlc")
                if not executable:
                    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
                        if root:
                            candidate_vlc = Path(root) / "VideoLAN" / "VLC" / "vlc.exe"
                            if candidate_vlc.is_file():
                                executable = str(candidate_vlc)
                                break
                if not executable or not Path(executable).is_file():
                    raise MusicPlaybackError(
                        "MCI could not play this file, and VLC fallback is enabled but VLC was not found. "
                        "Install VLC or select vlc.exe in Settings."
                    ) from exc
                command = [executable, "--qt-start-minimized", "--no-video", "--no-one-instance"]
                if loop:
                    command.append("--loop")
                else:
                    command.append("--play-and-exit")
                command.append(resolved)
                try:
                    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL,
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError as launch_error:
                    raise MusicPlaybackError(f"Could not launch VLC: {launch_error}") from launch_error
                stream.update(opened=True, paused=False, path=resolved, volume=initial_volume,
                              external=True, external_process=process)
                return
        stream.update(opened=True, paused=False, path=resolved, volume=initial_volume)
        try:
            self._send(f"setaudio {alias} volume to {initial_volume}")
            self._send(f"play {alias}" + (" repeat" if loop else ""))
        except Exception:
            try:
                self._close_stream_locked(stream)
            except MusicPlaybackError:
                logging.exception("Failed to close audio stream after initialization error")
            raise

    def _fade(self, stream, start, target, close_when_done=False):
        if stream.get("external"):
            if close_when_done:
                self._close_stream_locked(stream)
            return
        start = stream["volume"]
        stream["token"] += 1
        token = stream["token"]
        def worker():
            steps = self.fade_steps if self.fade_ms else 1
            delay = self.fade_ms / 1000 / steps if steps else 0
            try:
                for i in range(1, steps + 1):
                    if delay:
                        time.sleep(delay)
                    value = round(start + (target - start) * i / steps)
                    with self._lock:
                        if self._closed or token != stream["token"] or not stream["opened"]:
                            return
                        if not stream.get("external"):
                            self._send(f"setaudio {stream['alias']} volume to {value}")
                        stream["volume"] = value
                if close_when_done:
                    with self._lock:
                        if token == stream["token"] and stream["opened"]:
                            self._close_stream_locked(stream)
            except MusicPlaybackError:
                with self._lock:
                    if token == stream["token"] and stream["opened"]:
                        try:
                            self._close_stream_locked(stream)
                        except MusicPlaybackError:
                            stream.update(opened=False, paused=False, path=None)
        threading.Thread(target=worker, name="NullscapeAudioFade", daemon=True).start()

    def play(self, path, loop=True):
        with self._lock:
            if self._closed:
                raise MusicPlaybackError("Audio player has been shut down.")
            next_key = "auto_b" if self._active_auto == "auto_a" else "auto_a"
            incoming = self._streams[next_key]
            outgoing = self._streams.get(self._active_auto) if self._active_auto else None
            self._open_stream_locked(incoming, path, loop, 0)
            self._active_auto = next_key
            self._paused = False
            self._fade(incoming, 0, self._target_volume)
            if outgoing and outgoing["opened"]:
                self._fade(outgoing, self._target_volume, 0, close_when_done=True)

    def preview(self, path):
        with self._lock:
            if self._closed:
                raise MusicPlaybackError("Audio player has been shut down.")
            stream = self._streams["preview"]
            self._open_stream_locked(stream, path, False, 0)
            self._fade(stream, 0, self._preview_volume)

    def stop_preview(self):
        with self._lock:
            self._close_stream_locked(self._streams["preview"])

    def stop(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            self._active_auto = None
            self._paused = False
            if stream and stream["opened"]:
                self._fade(stream, self._target_volume, 0, close_when_done=True)

    def shutdown(self):
        with self._lock:
            self._closed = True
            self._active_auto = None
            self._paused = False
            for stream in self._streams.values():
                self._close_stream_locked(stream)

    def pause(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"] and not stream["paused"] and not stream.get("external"):
                self._send(f"pause {stream['alias']}")
                stream["paused"] = True
                self._paused = True

    def resume(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"] and stream["paused"] and not stream.get("external"):
                self._send(f"resume {stream['alias']}")
                stream["paused"] = False
                self._paused = False

    def set_volume(self, value):
        value = self._clamp_volume(value)
        with self._lock:
            self._target_volume = value
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"] and not stream.get("external"):
                self._fade(stream, value, value)

    def set_preview_volume(self, value):
        value = self._clamp_volume(value)
        with self._lock:
            self._preview_volume = value
            stream = self._streams["preview"]
            if stream["opened"] and not stream.get("external"):
                self._fade(stream, value, value)

    def _active_position(self, field):
        stream = self._streams.get(self._active_auto) if self._active_auto else None
        if not stream or not stream["opened"]:
            return None
        try:
            buffer = ctypes.create_unicode_buffer(512)
            self._send(f"status {stream['alias']} {field}", buffer)
            return max(0, int(buffer.value.strip()))
        except (ValueError, MusicPlaybackError):
            return None

    def playback_mode(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if not stream or not stream["opened"]:
                return "stopped"
            if stream.get("external"):
                process = stream.get("external_process")
                return "playing" if process is not None and process.poll() is None else "stopped"
            buffer = ctypes.create_unicode_buffer(512)
            self._send(f"status {stream['alias']} mode", buffer)
            return buffer.value.strip().lower()

    def set_fade_ms(self, value):
        with self._lock:
            self.fade_ms = max(0, min(5000, int(value)))

    def position_ms(self):
        with self._lock:
            return self._active_position("position")

    def duration_ms(self):
        with self._lock:
            return self._active_position("length")

    def seek(self, position_ms):
        if isinstance(position_ms, bool):
            raise ValueError("Position must be a non-negative integer.")
        try:
            position_ms = int(position_ms)
        except (TypeError, ValueError):
            raise ValueError("Position must be a non-negative integer.") from None
        if position_ms < 0:
            raise ValueError("Position must be a non-negative integer.")
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"]:
                duration = self._active_position("length")
                if duration is not None:
                    position_ms = min(position_ms, duration)
                self._send(f"seek {stream['alias']} to {position_ms}")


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
        self.playback_state = "Stopped"
        self._retry_at = None
        self._retry_count = 0
        self._retry_rule = None
        self._last_health_check = 0.0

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
            self._retry_at = None
            self._retry_rule = None
            self._retry_count = 0
            self.playback_state = "Stopped"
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
            self._retry_at = None
            self._retry_rule = None
            self._retry_count = 0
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
                    self._schedule_retry(match, str(exc))
                    self._record("error", str(exc), next_id)
                    return
                self._playing_rule_id = next_id
                self.playback_state = "Playing"
                message = f"Playing: {match.get('name') or Path(match['audio_path']).name}"
                self._record("play", message, next_id)
                if len(matches) <= 1:
                    self._notify(message)
            elif previous and previous.get("stop_on_exit", True):
                try:
                    self.player.stop()
                    self.playback_state = "Stopped"
                    self._playing_rule_id = None
                    self._record("stop", "Scenario ended · music stopped", str(previous.get("id")))
                    self._notify("Scenario ended · music stopped")
                except Exception as exc:
                    self._record("error", f"Could not stop scenario music: {exc}", str(previous.get("id")))
                    self._notify(f"Could not stop scenario music: {exc}")

    def _schedule_retry(self, rule, error):
        self._retry_count += 1
        self._retry_rule = rule
        if self._retry_count <= 3:
            self._retry_at = time.monotonic() + 2 ** self._retry_count
            self.playback_state = "Retry pending"
        else:
            self._retry_at = None
            self.playback_state = "Playback failed"
        self._record("recovery", f"{self.playback_state}: {error}", str(rule.get("id")))
        self._notify(f"{self.playback_state}: {error}")

    def tick(self, now=None):
        """Poll at most once per second; retry failures with bounded backoff."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._retry_at is not None:
                if now < self._retry_at:
                    return
                rule = self._retry_rule
                self._retry_at = None
                if rule is None:
                    return
                try:
                    self.player.play(str(rule["audio_path"]), loop=bool(rule.get("loop", True)))
                except Exception as exc:
                    self._schedule_retry(rule, str(exc))
                    return
                self._playing_rule_id = str(rule.get("id"))
                self.playback_state = "Playing"
                self._retry_rule = None
                self._record("recovery", "Playback recovered", self._playing_rule_id)
                self._notify("Playback recovered")
                return
            mode = getattr(self.player, "playback_mode", None)
            if not self._playing_rule_id or not callable(mode) or self.playback_state != "Playing":
                return
            if now - self._last_health_check < 1:
                return
            self._last_health_check = now
            rule = next((r for r in self.rules if str(r.get("id")) == self._playing_rule_id), None)
            if rule is None:
                return
            try:
                state = mode()
                if state in ("playing", "paused"):
                    return
                if state == "stopped" and not rule.get("loop", True):
                    self.playback_state = "Finished"
                    self._playing_rule_id = None
                    self._record("finish", "Track finished", str(rule.get("id")))
                    return
                raise MusicPlaybackError(f"Unexpected playback state: {state}")
            except Exception as exc:
                self._playing_rule_id = None
                self._schedule_retry(rule, str(exc))

    def playback_label(self):
        with self._lock:
            rule = next((r for r in self.rules if str(r.get("id")) == self._playing_rule_id), None)
            return f"{self.playback_state} · {rule.get('name', 'Unnamed')}" if rule else self.playback_state

    def set_fade_ms(self, value):
        action = getattr(self.player, "set_fade_ms", None)
        if callable(action):
            action(value)

    def preview(self, path: str) -> None:
        with self._lock:
            try:
                preview_action = getattr(self.player, "preview", None)
                if callable(preview_action):
                    preview_action(str(path))
                else:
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
            self.playback_state = "Paused"
            self._record("pause", "Playback paused")
            self._notify("Playback paused")

    def resume(self) -> None:
        with self._lock:
            action = getattr(self.player, "resume", None)
            if not callable(action):
                raise MusicPlaybackError("Resume is not supported by the active audio player.")
            action()
            self.playback_state = "Playing" if self._playing_rule_id else "Stopped"
            self._record("resume", "Playback resumed")
            self._notify("Playback resumed")

    def set_volume(self, value: int) -> None:
        value = WindowsMciPlayer._clamp_volume(value)
        with self._lock:
            action = getattr(self.player, "set_volume", None)
            if not callable(action):
                raise MusicPlaybackError("Volume control is not supported by the active audio player.")
            action(value)

    def set_preview_volume(self, value: int) -> None:
        value = WindowsMciPlayer._clamp_volume(value)
        with self._lock:
            action = getattr(self.player, "set_preview_volume", None)
            if not callable(action):
                raise MusicPlaybackError("Separate preview volume is not supported by the active audio player.")
            action(value)

    def stop(self):
        with self._lock:
            try:
                self.player.stop()
            finally:
                self._playing_rule_id = None
                self._matched_rule_id = None
                self._retry_at = None
                self._retry_rule = None
                self.playback_state = "Stopped"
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
                self._retry_at = None
                self._retry_rule = None
                self.playback_state = "Stopped"
                self._last_signature = None
                self._manual_stop_signature = None
                self._record("shutdown", "Playback shut down")

    def _notify(self, message):
        if self.on_status:
            self.on_status(message)
