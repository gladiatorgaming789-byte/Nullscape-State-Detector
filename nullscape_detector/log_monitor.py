from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import os
import threading
import time
import uuid
from typing import Callable

from .log_parser import MusicMatch, identify_final_stand, parse_bloxstrap_difficulty, parse_bloxstrap_level
from .celestial_tracker import CelestialEncounterTracker


@dataclass
class LogStatus:
    path: str | None = None
    message: str = "Waiting for Roblox log"
    last_match: MusicMatch | None = None
    last_match_time: float | None = None
    last_activity: float | None = None
    current_level: int | None = None
    current_difficulty: str | None = None
    celestial_fight: bool = False
    session_id: str | None = None
    lines_processed: int = 0
    pending_lines: int = 0
    last_line: str | None = None


class RobloxLogMonitor:
    QUIET_AFTER_SECONDS = 20.0
    MAX_LINES_PER_POLL = 10
    MAX_CHARS_PER_POLL = 256 * 1024

    def __init__(self, folders: list[str], callback: Callable[[str, object], None], poll_seconds: float = 0.1):
        self.folders = list(folders)
        self._folders_lock = threading.Lock()
        self.callback = callback
        self.poll_seconds = max(0.1, poll_seconds)
        self.status = LogStatus()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._path: Path | None = None
        self._offset = 0
        self._partial = ""
        self._pending_lines: list[str] = []
        self._identity: tuple[int, int] | None = None
        self._last_output_monotonic: float | None = None
        self._health_message: str | None = None
        self._celestial_tracker = CelestialEncounterTracker()
        self._last_music_key: tuple[str, int | None] | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="RobloxLogMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def update_folders(self, folders: list[str]) -> None:
        # The monitor thread owns its file cursor and buffers. Only replace the
        # folder list here; never mutate those worker-owned fields from Tk.
        with self._folders_lock:
            self.folders = list(folders)

    def _find_active_log(self) -> Path | None:
        found: list[tuple[float, Path]] = []
        with self._folders_lock:
            folders = tuple(self.folders)
        for folder in folders:
            try:
                directory = Path(os.path.expandvars(folder)).expanduser()
                if not directory.is_dir():
                    continue
                for candidate in directory.glob("*.log"):
                    try:
                        stat = candidate.stat()
                        if candidate.is_file():
                            found.append((stat.st_mtime, candidate))
                    except OSError:
                        continue
            except OSError:
                continue
        return max(found, key=lambda item: item[0])[1] if found else None

    def _emit_status(self) -> None:
        self.callback("status", replace(self.status))

    def _restore_context(self, path: Path, end: int) -> int:
        """Read a snapshot for context only; never replay historical music or UI events."""
        tracker = CelestialEncounterTracker()
        level = difficulty = None
        offset = 0
        with path.open("rb") as handle:
            while not self._stop.is_set() and handle.tell() < end:
                remaining = end - handle.tell()
                raw = handle.readline(remaining)
                if not raw or not raw.endswith(b"\n"):
                    break
                offset = handle.tell()
                line = raw.decode("utf-8", errors="replace")
                found_level = parse_bloxstrap_level(line)
                found_difficulty = parse_bloxstrap_difficulty(line)
                if found_level is not None:
                    level = found_level
                if found_difficulty is not None:
                    difficulty = found_difficulty
                tracker.process(line)
        self._celestial_tracker = tracker
        self.status.current_level = level
        self.status.current_difficulty = difficulty
        self.status.celestial_fight = tracker.fight_state == "started"
        if level is not None:
            self.callback("level", level)
        if difficulty is not None:
            self.callback("difficulty", difficulty)
        if tracker.encounter:
            self.callback("celestial_stage", {
                "kind": "encounter", "encounter": tracker.encounter,
                "label": f"Encounter {tracker.encounter}",
                "details": "Restored from existing log",
            })
        if self.status.celestial_fight:
            self.callback("celestial_fight", True)
        return offset

    def _switch_file(self, path: Path, skip_existing: bool = True) -> None:
        self._path = path
        self.status.session_id = uuid.uuid4().hex
        self._offset = 0
        self._partial = ""
        self._pending_lines.clear()
        self._last_output_monotonic = None
        self._health_message = None
        self.status.current_level = None
        self.status.current_difficulty = None
        self.status.lines_processed = 0
        self.status.pending_lines = 0
        self.status.last_line = None
        self._last_music_key = None
        self.status.last_match = None
        self.status.last_match_time = None
        self.status.last_activity = None
        self.status.celestial_fight = False
        self._celestial_tracker.reset()
        self.callback("celestial_fight", False)
        self.callback("celestial_fight_end", None)
        self.callback("celestial_stage", None)
        self.callback("level", None)
        self.callback("difficulty", None)
        try:
            stat = path.stat()
            self._identity = (stat.st_dev, stat.st_ino)
            # Restore context without replaying historical music. Leave any
            # incomplete final line for the normal live reader.
            self._offset = self._restore_context(path, stat.st_size) if skip_existing else 0
            self.status.path = str(path)
            self.status.message = "Connected; waiting for new log output"
            message = "Attached to active log; restored latest context without replaying music" if skip_existing else "Active log replaced or truncated; reading fresh session contents"
            self.callback("diagnostic", {"timestamp": time.time(), "category": "Connection", "message": message, "line": str(path)})
            self._emit_status()
        except OSError:
            self._identity = None
            self.status.message = "Log temporarily unavailable"
            self._emit_status()

    def _read_new(self) -> None:
        path = self._path
        if path is None:
            return
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity != self._identity or stat.st_size < self._offset:
                self._switch_file(path, skip_existing=False)
            with path.open("r", encoding="utf-8", errors="replace", newline=None) as handle:
                handle.seek(self._offset)
                chunk = handle.read(self.MAX_CHARS_PER_POLL)
                self._offset = handle.tell()
            if chunk:
                self.status.last_activity = time.time()
                self._last_output_monotonic = time.monotonic()
                self._health_message = "Receiving Roblox log output"
                self.status.message = self._health_message
                self._emit_status()
                combined = self._partial + chunk
                complete_lines = combined.splitlines(keepends=True)
                self._partial = ""
                if complete_lines and not complete_lines[-1].endswith(("\n", "\r")):
                    self._partial = complete_lines.pop()
                self._pending_lines.extend(complete_lines)

            # Work through at most ten complete lines per poll. Any backlog
            # remains ordered for the next poll; historical file contents
            # are skipped when a log is first attached.
            batch = self._pending_lines[:self.MAX_LINES_PER_POLL]
            del self._pending_lines[:len(batch)]
            self.status.pending_lines = len(self._pending_lines)
            for line in batch:
                self.status.lines_processed += 1
                self.status.last_line = line.rstrip("\r\n")[:500]
                detections: list[str] = []
                level = parse_bloxstrap_level(line)
                level_changed = False
                if level is not None:
                    self.callback("level_seen", level)
                    if level != self.status.current_level:
                        previous = self.status.current_level
                        self.status.current_level = level
                        self.status.last_match = None
                        self.status.last_match_time = None
                        self._last_music_key = None
                        level_changed = True
                        self.callback("level", level)
                        detections.append(f"Level: {previous if previous is not None else 'unknown'} → {level}")
                difficulty = parse_bloxstrap_difficulty(line)
                if difficulty is not None:
                    self.callback("difficulty_seen", difficulty)
                    if difficulty != self.status.current_difficulty:
                        previous = self.status.current_difficulty
                        self.status.current_difficulty = difficulty
                        self.callback("difficulty", difficulty)
                        detections.append(f"Difficulty: {previous or 'unknown'} → {difficulty}")
                celestial_event = self._celestial_tracker.process(line)
                if celestial_event:
                    if celestial_event["kind"] == "encounter":
                        self.callback("celestial_stage", celestial_event)
                        detections.append(f"Celestial encounter: {celestial_event.get('label', celestial_event.get('encounter'))}")
                    elif celestial_event["state"] == "started":
                        self.status.celestial_fight = True
                        self.callback("celestial_fight", True)
                        detections.append("Celestial fight started")
                    else:
                        self.status.celestial_fight = False
                        self.callback("celestial_fight_end", celestial_event)
                        detections.append("Celestial fight ended")
                match = identify_final_stand(line)
                if match and level_changed:
                    detections.append(f"Final Stand marker ignored on higher-priority level-transition line: {match.identifier}")
                elif match:
                    music_key = (match.identifier, self.status.current_level)
                    self.status.last_match = match
                    self.status.last_match_time = time.time()
                    if music_key == self._last_music_key:
                        detections.append(f"Duplicate Final Stand identifier ignored: {match.identifier}")
                    else:
                        self._last_music_key = music_key
                        self.callback("music", match)
                        detections.append(f"Final Stand identifier: {match.identifier}")
                # Keep the trace useful without recording every unrelated engine line.
                if detections or "[FLog::CreatorOutput]" in line:
                    self.callback("diagnostic", {
                        "timestamp": time.time(),
                        "category": "Detection" if detections else "Trace",
                        "message": "; ".join(detections) if detections else "CreatorOutput line had no recognized detector event",
                        "line": line.rstrip("\r\n")[:500],
                    })

            if not chunk and not batch:
                if self._health_message == "Log temporarily unavailable; retrying":
                    self._health_message = "Connected; waiting for new log output"
                    self.status.message = self._health_message
                    self._emit_status()
                elif self._last_output_monotonic is not None:
                    quiet_for = time.monotonic() - self._last_output_monotonic
                    if quiet_for >= self.QUIET_AFTER_SECONDS:
                        message = "Connected; log is quiet (waiting for new lines)"
                        if self._health_message != message:
                            self._health_message = message
                            self.status.message = message
                            self._emit_status()
        except (OSError, ValueError) as exc:
            self.callback("diagnostic", {"timestamp": time.time(), "category": "Warning", "message": f"Log read failed: {exc}", "line": str(path)})
            message = "Log temporarily unavailable; retrying"
            if self._health_message != message:
                self._health_message = message
                self.status.message = message
                self._emit_status()

    def _run(self) -> None:
        while not self._stop.is_set():
            active = self._find_active_log()
            if active != self._path:
                if active is None:
                    if self._path is not None:
                        self.callback("diagnostic", {"timestamp": time.time(), "category": "Connection", "message": "No active Roblox log remains", "line": str(self._path)})
                        self.status.path = None
                        self.status.message = "No Roblox log found"
                        self.status.current_level = None
                        self.status.current_difficulty = None
                        self.status.last_match = None
                        self.status.last_match_time = None
                        self.status.lines_processed = 0
                        self.status.pending_lines = 0
                        self.status.last_line = None
                        self._last_music_key = None
                        self.status.last_activity = None
                        self.status.celestial_fight = False
                        self._celestial_tracker.reset()
                        self.callback("celestial_fight", False)
                        self.callback("celestial_fight_end", None)
                        self.callback("celestial_stage", None)
                        self.callback("level", None)
                        self.callback("difficulty", None)
                        self._emit_status()
                    self._path = None
                    self._identity = None
                    self._offset = 0
                    self._partial = ""
                    self._pending_lines.clear()
                    self._last_output_monotonic = None
                    self._health_message = None
                else:
                    self._switch_file(active)
            if self._path is not None:
                self._read_new()
            self._stop.wait(self.poll_seconds)
