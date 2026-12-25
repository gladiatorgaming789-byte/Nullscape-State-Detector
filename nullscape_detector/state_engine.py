from __future__ import annotations

from dataclasses import dataclass
import time

from .log_parser import MusicMatch
from .pixel_detector import PixelReading


@dataclass
class CombinedState:
    phase: str = "Waiting for pixel signal"
    music: str = "No Final Stand identifier detected"
    level: str = "No level detected"
    in_final_stand: bool = False
    pixel_updated: float | None = None
    log_updated: float | None = None
    level_updated: float | None = None
    last_transition_reason: str = "Waiting for detection events"
    last_transition_at: float | None = None


class StateEngine:
    """Keeps phase, music detection, and BloxstrapRPC level independent."""

    def __init__(self):
        self.state = CombinedState()

    def update_pixel(self, reading: PixelReading) -> CombinedState:
        self.state.pixel_updated = reading.timestamp
        self.state.phase = reading.phase or ("Pixel unavailable" if reading.error else "Unmatched / calibrate colors")
        return self.state

    def _transition(self, reason: str) -> None:
        self.state.last_transition_reason = reason
        self.state.last_transition_at = time.time()

    def update_music(self, match: MusicMatch) -> CombinedState:
        now = time.time()
        was_active = self.state.in_final_stand
        previous_music = self.state.music
        self.state.log_updated = now
        self.state.music = f"{match.label} — {match.identifier}"
        self.state.in_final_stand = True
        if not was_active:
            self._transition(f"Final Stand entered: {match.identifier}")
        elif previous_music != self.state.music:
            self._transition(f"Final Stand identifier changed: {match.identifier}")
        else:
            self._transition(f"Repeated Final Stand identifier refreshed: {match.identifier}")
        return self.state

    def update_level(self, level: int | None) -> CombinedState:
        previous_level = self.state.level
        next_level = f"Level {level}" if level is not None else "No level detected"
        if next_level == previous_level:
            if level is None and self.state.in_final_stand:
                self.state.in_final_stand = False
                self.state.music = "No Final Stand identifier detected"
                self.state.log_updated = None
                self._transition("Log session cleared while no level was active")
            return self.state

        was_in_final_stand = self.state.in_final_stand
        if level is None:
            self.state.in_final_stand = False
            self.state.music = "No Final Stand identifier detected"
            reason = "Level information cleared; Final Stand state reset"
        elif previous_level not in (None, "No level detected"):
            self.state.in_final_stand = False
            self.state.music = "Not in Final Stand"
            reason = f"Level changed: {previous_level} → {next_level}"
            if was_in_final_stand:
                reason += "; Final Stand ended"
        else:
            reason = f"Initial level detected: {next_level}"

        self.state.level = next_level
        self.state.level_updated = time.time() if level is not None else None
        self._transition(reason)
        return self.state

    def reset_session(self) -> CombinedState:
        self.state.in_final_stand = False
        self.state.music = "No Final Stand identifier detected"
        self.state.level = "No level detected"
        self.state.log_updated = None
        self.state.level_updated = None
        self._transition("Log session reset")
        return self.state

    def age_label(self, timestamp: float | None) -> str:
        if timestamp is None:
            return "No reading yet"
        age = max(0, int(time.time() - timestamp))
        return "Just now" if age < 3 else f"{age}s ago"
