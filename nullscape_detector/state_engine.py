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


class StateEngine:
    """Keeps phase, music detection, and BloxstrapRPC level independent."""

    def __init__(self):
        self.state = CombinedState()

    def update_pixel(self, reading: PixelReading) -> CombinedState:
        self.state.pixel_updated = reading.timestamp
        self.state.phase = reading.phase or ("Pixel unavailable" if reading.error else "Unmatched / calibrate colors")
        return self.state

    def update_music(self, match: MusicMatch) -> CombinedState:
        self.state.log_updated = time.time()
        self.state.music = f"{match.label} — {match.identifier}"
        self.state.in_final_stand = True
        return self.state

    def update_level(self, level: int | None) -> CombinedState:
        previous_level = self.state.level
        # Music can start before Bloxstrap reports the new level. Preserve
        # a recent match across the first forward level transition.
        recent_match = (self.state.in_final_stand and self.state.log_updated is not None
                        and time.time() - self.state.log_updated < 45
                        and previous_level.startswith("Level ")
                        and level is not None
                        and level == int(previous_level.split()[1]) + 1)
        if recent_match:
            # Consume the grace period so a later transition still ends it.
            self.state.log_updated = None
        elif level is not None and previous_level not in (None, "No level detected") and f"Level {level}" != previous_level:
            self.state.in_final_stand = False
            self.state.music = "Not in Final Stand"
        elif level is None:
            self.state.in_final_stand = False
            self.state.music = "No Final Stand identifier detected"
        self.state.level = f"Level {level}" if level is not None else "No level detected"
        self.state.level_updated = time.time() if level is not None else None
        return self.state

    def age_label(self, timestamp: float | None) -> str:
        if timestamp is None:
            return "No reading yet"
        age = max(0, int(time.time() - timestamp))
        return "Just now" if age < 3 else f"{age}s ago"
