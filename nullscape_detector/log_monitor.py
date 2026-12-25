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


class RobloxLogMonitor:
    QUIET_AFTER_SECONDS = 20.0
    MAX_LINES_PER_POLL = 10

    def __init__(self, folders: list[str], callback: Callable[[str, object], None], poll_seconds: float = 0.6):
        self.folders = list(folders)
        self.callback = callback
        self.poll_seconds = max(0.2, poll_seconds)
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
        self.folders = list(folders)
        self._path = None
        self._identity = None
        self._offset = 0
        self._partial = ""
        self._pending_lines.clear()

    def _find_active_log(self) -> Path | None:
        found: list[tuple[float, Path]] = []
        for folder in self.folders:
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

    def _switch_file(self, path: Path) -> None:
        self._path = path
        self.status.session_id = uuid.uuid4().hex
        self._offset = 0
        self._partial = ""
        self._pending_lines.clear()
        self._last_output_monotonic = None
        self._health_message = None
        self.status.current_level = None
        self.status.current_difficulty = None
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
            # Ignore existing contents: they may describe earlier rounds or
            # encounters and must not be replayed as live detections.
            self._offset = stat.st_size
            self.status.path = str(path)
            self.status.message = "Connected; waiting for new log output"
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
                self._switch_file(path)
            with path.open("r", encoding="utf-8", errors="replace", newline=None) as handle:
                handle.seek(self._offset)
                chunk = handle.read()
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
                if complete_lines and not complete_lines[-1].endswith(("\\n", "\\r")):
                    self._partial = complete_lines.pop()
                self._pending_lines.extend(complete_lines)

            # Work through at most ten complete lines per poll. Any backlog
            # remains ordered for the next poll; historical file contents
            # are skipped when a log is first attached.
            batch = self._pending_lines[:self.MAX_LINES_PER_POLL]
            del self._pending_lines[:len(batch)]
            for line in batch:
                level = parse_bloxstrap_level(line)
                if level is not None and level != self.status.current_level:
                    self.status.current_level = level
                    self.callback("level", level)
                difficulty = parse_bloxstrap_difficulty(line)
                if difficulty is not None and difficulty != self.status.current_difficulty:
                    self.status.current_difficulty = difficulty
                    self.callback("difficulty", difficulty)
                celestial_event = self._celestial_tracker.process(line)
                if celestial_event:
                    if celestial_event["kind"] == "encounter":
                        self.callback("celestial_stage", celestial_event)
                    elif celestial_event["state"] == "started":
                        self.status.celestial_fight = True
                        self.callback("celestial_fight", True)
                    else:
                        self.status.celestial_fight = False
                        self.callback("celestial_fight_end", celestial_event)
                match = identify_final_stand(line)
                if match:
                    self.status.last_match = match
                    self.status.last_match_time = time.time()
                    self.callback("music", match)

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
        except (OSError, ValueError):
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
                        self.status.path = None
                        self.status.message = "No Roblox log found"
                        self.status.current_level = None
                        self.status.current_difficulty = None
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
