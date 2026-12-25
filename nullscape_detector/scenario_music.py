from __future__ import annotations

import os
from pathlib import Path
import threading
import time
import uuid
import logging
import shutil
import subprocess
from typing import Callable, Protocol

from .config import PHASES
from .log_parser import parse_level_value


class AudioPlayer(Protocol):
    def play(self, path: str, loop: bool = True) -> None: ...
    def stop(self) -> None: ...


class MusicPlaybackError(RuntimeError):
    pass


class JustPlaybackPlayer:
    """Dual automatic decks and an isolated preview deck using just_playback/miniaudio."""

    def __init__(self, fade_ms=1200, fade_steps=12, volume=700, preview_volume=500,
                 audio_fallback="disabled", vlc_path=""):
        try:
            from just_playback import Playback
        except ImportError as exc:
            raise MusicPlaybackError(
                "Audio library missing. Install project dependencies with: "
                "py -m pip install -r requirements.txt"
            ) from exc
        self._Playback = Playback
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

    @staticmethod
    def _new_stream(key):
        return {"alias": key + "_" + uuid.uuid4().hex[:6], "opened": False,
                "paused": False, "token": 0, "path": None, "volume": 0,
                "playback": None, "external_process": None, "external": False}

    @staticmethod
    def _clamp_volume(value):
        if isinstance(value, bool):
            raise ValueError("Volume must be an integer from 0 to 1000.")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("Volume must be an integer from 0 to 1000.") from None
        return max(0, min(1000, value))

    def _launch_vlc_locked(self, stream, resolved, loop, initial_volume, cause):
        executable = self.vlc_path or shutil.which("vlc")
        if not executable:
            for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
                if root:
                    candidate = Path(root) / "VideoLAN" / "VLC" / "vlc.exe"
                    if candidate.is_file():
                        executable = str(candidate)
                        break
        if not executable or not Path(executable).is_file():
            raise MusicPlaybackError(
                "The audio library could not play this file, and VLC fallback is enabled "
                "but VLC was not found. Install VLC or select vlc.exe in Settings."
            ) from cause
        command = [executable, "--qt-start-minimized", "--no-video", "--no-one-instance"]
        command.append("--loop" if loop else "--play-and-exit")
        command.append(resolved)
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise MusicPlaybackError(f"Could not launch VLC: {exc}") from exc
        stream.update(opened=True, paused=False, path=resolved, volume=initial_volume,
                      external=True, external_process=process, playback=None)

    def _close_stream_locked(self, stream):
        stream["token"] += 1
        if not stream["opened"]:
            return
        process = stream.get("external_process")
        playback = stream.get("playback")
        if process is not None:
            try:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                logging.exception("Could not stop external VLC playback")
        elif playback is not None:
            try:
                playback.stop()
            except Exception:
                logging.debug("Audio playback was already stopped", exc_info=True)
            try:
                playback.close()
            except Exception:
                logging.debug("Audio playback resources were already closed", exc_info=True)
        stream.update(opened=False, paused=False, path=None, external=False,
                      external_process=None, playback=None, volume=0)

    def _open_stream_locked(self, stream, path, loop, initial_volume):
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise MusicPlaybackError(f"Audio file not found: {candidate}")
        suffix = candidate.suffix.casefold()
        supported = {".mp3", ".wav", ".flac", ".ogg", ".opus"}
        if suffix not in supported:
            raise MusicPlaybackError("Choose an MP3, WAV, FLAC, OGG, or OPUS audio file.")
        resolved = str(candidate.resolve())
        self._close_stream_locked(stream)
        try:
            playback = self._Playback()
            playback.load_file(resolved)
            playback.loop_at_end(bool(loop))
            playback.set_volume(initial_volume / 1000.0)
            playback.play()
            stream.update(opened=True, paused=False, path=resolved, volume=initial_volume,
                          playback=playback, external=False, external_process=None)
        except Exception as exc:
            try:
                if "playback" in locals():
                    playback.close()
            except Exception:
                logging.debug("Could not release failed audio decoder", exc_info=True)
            if self.audio_fallback != "vlc":
                raise MusicPlaybackError(f"Audio library could not open or play '{candidate.name}': {exc}") from exc
            self._launch_vlc_locked(stream, resolved, loop, initial_volume, exc)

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
                        playback = stream.get("playback")
                        if playback is None:
                            return
                        playback.set_volume(value / 1000.0)
                        stream["volume"] = value
                if close_when_done:
                    with self._lock:
                        if token == stream["token"] and stream["opened"]:
                            self._close_stream_locked(stream)
            except Exception:
                logging.exception("Audio fade failed")
                with self._lock:
                    if token == stream["token"] and stream["opened"]:
                        self._close_stream_locked(stream)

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
            self._open_stream_locked(stream, path, False, self._preview_volume)
            if not stream.get("external"):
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
                if stream.get("external"):
                    self._close_stream_locked(stream)
                else:
                    self._fade(stream, self._target_volume, 0, close_when_done=True)

    def shutdown(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._active_auto = None
            self._paused = False
            for stream in self._streams.values():
                self._close_stream_locked(stream)

    def pause(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"] and not stream["paused"] and not stream.get("external"):
                playback = stream.get("playback")
                if playback is not None:
                    playback.pause()
                    stream["paused"] = True
                    self._paused = True

    def resume(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if stream and stream["opened"] and stream["paused"] and not stream.get("external"):
                playback = stream.get("playback")
                if playback is not None:
                    playback.resume()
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
        if not stream or not stream["opened"] or stream.get("external"):
            return None
        playback = stream.get("playback")
        if playback is None:
            return None
        try:
            seconds = playback.curr_pos if field == "position" else playback.duration
            return max(0, int(float(seconds) * 1000))
        except Exception:
            return None

    def playback_mode(self):
        with self._lock:
            stream = self._streams.get(self._active_auto) if self._active_auto else None
            if not stream or not stream["opened"]:
                return "stopped"
            if stream.get("external"):
                process = stream.get("external_process")
                return "playing" if process is not None and process.poll() is None else "stopped"
            playback = stream.get("playback")
            if playback is None or not playback.active:
                return "stopped"
            if playback.paused:
                return "paused"
            return "playing" if playback.playing else "stopped"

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
            if stream and stream["opened"] and not stream.get("external"):
                playback = stream.get("playback")
                if playback is not None:
                    duration = self._active_position("length")
                    if duration is not None:
                        position_ms = min(position_ms, duration)
                    playback.seek(position_ms / 1000.0)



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
        self._segment_rule_id = None
        self._segment_phase = None
        self._segment_start_ms = 0
        self._segment_end_ms = None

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
            detected_level = parse_level_value(level)
            minimum = rule.get("min_level")
            maximum = rule.get("max_level")
            if minimum is not None and maximum is not None:
                required = f"{minimum}–{maximum}"
            elif minimum is not None:
                required = f"{minimum}+"
            else:
                required = f"up to {maximum}"
            if detected_level is None:
                detail = f"Level range (level unknown; required {required})"
                ok = False
            else:
                detail = f"Level range (detected {detected_level}; required {required})"
                ok = (minimum is None or detected_level >= minimum) and (maximum is None or detected_level <= maximum)
            checks.append((detail, bool(ok)))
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
        if phase == "Lobby" and rule.get("phase", "any") == "any" and rule.get("include_lobby") is not True:
            excluded.append("Lobby excluded (enable Include Lobby to allow this rule)")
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

    def _set_collapse_segment(self, rule, phase, seek_to_start=False):
        marker = rule.get("collapse_time_ms") if rule else None
        if isinstance(marker, bool) or not isinstance(marker, int) or marker < 1000 or phase not in ("Regular Round", "Collapse"):
            self._segment_rule_id = None
            self._segment_phase = None
            self._segment_start_ms = 0
            self._segment_end_ms = None
            return
        duration_reader = getattr(self.player, "duration_ms", None)
        duration = duration_reader() if callable(duration_reader) else None
        if isinstance(duration, int) and duration > 0 and marker >= duration:
            self._segment_rule_id = None
            self._segment_phase = None
            self._segment_start_ms = 0
            self._segment_end_ms = None
            self._notify(f'Collapse timestamp for "{rule.get("name", "track")}" must be before the track ends')
            return
        self._segment_rule_id = str(rule.get("id"))
        self._segment_phase = phase
        self._segment_start_ms = marker if phase == "Collapse" else 0
        self._segment_end_ms = duration if phase == "Collapse" else marker
        if seek_to_start:
            seeker = getattr(self.player, "seek", None)
            if callable(seeker):
                seeker(self._segment_start_ms)

    def _maintain_collapse_segment(self):
        if not self._segment_rule_id or self._segment_rule_id != self._playing_rule_id or self._segment_end_ms is None:
            return
        reader = getattr(self.player, "position_ms", None)
        seeker = getattr(self.player, "seek", None)
        if not callable(reader) or not callable(seeker):
            return
        position = reader()
        if not isinstance(position, int) or isinstance(position, bool):
            return
        if self._segment_phase == "Regular Round" and position >= self._segment_end_ms:
            seeker(0)
        elif self._segment_phase == "Collapse" and position >= self._segment_end_ms - 80:
            seeker(self._segment_start_ms)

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
            self._segment_rule_id = None
            self._segment_phase = None
            self._segment_start_ms = 0
            self._segment_end_ms = None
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
                if match is not None and match.get("collapse_time_ms") is not None and phase != self._segment_phase:
                    self._set_collapse_segment(match, phase, seek_to_start=True)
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
                    has_marker = isinstance(match.get("collapse_time_ms"), int) and not isinstance(match.get("collapse_time_ms"), bool)
                    self.player.play(str(match["audio_path"]), loop=True if has_marker else bool(match.get("loop", True)))
                    resume_position = self._saved_positions_ms.pop(next_id, None)
                    seeker = getattr(self.player, "seek", None)
                    if has_marker:
                        self._set_collapse_segment(match, phase, seek_to_start=True)
                    elif resume_position is not None and resume_position > 0 and callable(seeker):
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
            if self._playing_rule_id and self.playback_state == "Playing":
                try:
                    self._maintain_collapse_segment()
                except Exception as exc:
                    self._record("error", f"Collapse segment loop failed: {exc}", self._playing_rule_id)
                    self._notify(f"Collapse segment loop failed: {exc}")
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
            action = getattr(self.player, "seek", None)
            if not callable(action):
                raise MusicPlaybackError("Seeking is not supported by the active audio player.")
            action(position_ms)

    def set_volume(self, value: int) -> None:
        value = JustPlaybackPlayer._clamp_volume(value)
        with self._lock:
            action = getattr(self.player, "set_volume", None)
            if not callable(action):
                raise MusicPlaybackError("Volume control is not supported by the active audio player.")
            action(value)

    def set_preview_volume(self, value: int) -> None:
        value = JustPlaybackPlayer._clamp_volume(value)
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
                self._segment_rule_id = None
                self._segment_phase = None
                self._segment_start_ms = 0
                self._segment_end_ms = None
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
