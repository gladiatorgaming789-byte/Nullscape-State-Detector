from __future__ import annotations

from dataclasses import dataclass
import time

from .log_parser import MusicMatch, parse_level_value
from .pixel_detector import PixelReading


@dataclass
class CombinedState:
    phase: str = "Lobby"
    music: str = "No Final Stand identifier detected"
    level: str = "No level detected"
    level_number: int | None = None
    in_final_stand: bool = False
    pixel_updated: float | None = None
    log_updated: float | None = None
    level_updated: float | None = None
    difficulty: str | None = None
    difficulty_updated: float | None = None
    celestial_encounter: int | None = None
    celestial_fight: bool = False
    celestial_updated: float | None = None
    session_id: str | None = None
    last_transition_reason: str = "Waiting for detection events"
    last_transition_at: float | None = None


class StateEngine:
    """Combines independent signals, their freshness, and session identity."""

    # A signal can remain useful while quiet, but old values eventually become
    # explicitly unknown instead of silently matching music rules forever.
    STALE_AFTER_SECONDS = {
        "pixel": 5.0,
        "level": 600.0,
        "difficulty": 600.0,
        "celestial": 600.0,
    }
    CONFIDENCE_WINDOWS = {
        "pixel": (1.5, 5.0),
        "music": (30.0, 180.0),
        "level": (60.0, 600.0),
        "difficulty": (60.0, 600.0),
        "celestial": (60.0, 600.0),
    }

    def __init__(self):
        self.state = CombinedState()

    def _transition(self, reason: str) -> None:
        self.state.last_transition_reason = reason
        self.state.last_transition_at = time.time()

    def start_session(self, session_id: str | None) -> CombinedState:
        """Start a clean log-derived state scope for one Roblox log identity."""
        return self.reset_session(session_id=session_id)

    def update_pixel(self, reading: PixelReading) -> CombinedState:
        self.state.pixel_updated = reading.timestamp
        self.state.phase = reading.phase or "Lobby"
        return self.state

    def update_music(self, match: MusicMatch) -> CombinedState:
        was_active = self.state.in_final_stand
        previous_music = self.state.music
        self.state.log_updated = time.time()
        self.state.music = f"{match.label} — {match.identifier}"
        self.state.in_final_stand = True
        if not was_active:
            self._transition(f"Final Stand entered: {match.identifier}")
        elif previous_music != self.state.music:
            self._transition(f"Final Stand identifier changed: {match.identifier}")
        return self.state

    def update_level(self, level: int | None) -> CombinedState:
        level = parse_level_value(level)
        previous_level = self.state.level
        next_level = f"Level {level}" if level is not None else "No level detected"
        if next_level == previous_level:
            self.state.level_number = level
            if level is None and self.state.in_final_stand:
                self.state.in_final_stand = False
                self.state.music = "No Final Stand identifier detected"
                self.state.log_updated = None
                self._transition("Log session cleared while no level was active")
            elif level is not None:
                self.state.level_updated = time.time()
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
        self.state.level_number = level
        self.state.level_updated = time.time() if level is not None else None
        self._transition(reason)
        return self.state

    def touch_level(self, level: int) -> None:
        """Refresh level freshness for repeated RPC updates without creating transitions."""
        if self.state.level == f"Level {level}":
            self.state.level_updated = time.time()

    def update_difficulty(self, difficulty: str | None) -> CombinedState:
        normalized = difficulty.strip() if isinstance(difficulty, str) else None
        if normalized == self.state.difficulty:
            if normalized is not None:
                self.state.difficulty_updated = time.time()
            return self.state
        previous = self.state.difficulty
        self.state.difficulty = normalized or None
        self.state.difficulty_updated = time.time() if normalized else None
        if normalized:
            self._transition(
                f"Difficulty detected: {normalized}" if previous is None
                else f"Difficulty changed: {previous} → {normalized}"
            )
        elif previous is not None:
            self._transition("Difficulty information expired or was cleared")
        return self.state

    def touch_difficulty(self, difficulty: str) -> None:
        if self.state.difficulty and self.state.difficulty.casefold() == difficulty.casefold():
            self.state.difficulty_updated = time.time()

    def update_celestial(self, encounter: int | None = None, fight: bool | None = None) -> CombinedState:
        changed = False
        if encounter != self.state.celestial_encounter:
            self.state.celestial_encounter = encounter
            changed = True
        if fight is not None and bool(fight) != self.state.celestial_fight:
            self.state.celestial_fight = bool(fight)
            changed = True
        if encounter is not None or (fight is not None and fight):
            self.state.celestial_updated = time.time()
        elif changed and encounter is None and not self.state.celestial_fight:
            self.state.celestial_updated = None
        if changed:
            self._transition(
                f"Celestial encounter {encounter} / {'fight active' if self.state.celestial_fight else 'not fighting'}"
                if encounter is not None or self.state.celestial_fight
                else "Celestial state cleared"
            )
        return self.state

    def confidence(self, source: str, now: float | None = None) -> dict[str, float | str | None]:
        """Return a deterministic freshness/confidence estimate for a signal."""
        fields = {
            "pixel": self.state.pixel_updated,
            "music": self.state.log_updated,
            "level": self.state.level_updated,
            "difficulty": self.state.difficulty_updated,
            "celestial": self.state.celestial_updated,
        }
        if source not in fields:
            raise ValueError(f"Unknown signal source: {source}")
        updated = fields[source]
        if updated is None:
            return {"status": "unknown", "score": 0.0, "age_seconds": None}
        age = max(0.0, (time.time() if now is None else now) - updated)
        fresh, stale = self.CONFIDENCE_WINDOWS[source]
        if age <= fresh:
            status, score = "high", 1.0 - 0.2 * (age / max(fresh, 0.001))
        elif age <= stale:
            status, score = "medium", 0.8 * (stale - age) / max(stale - fresh, 0.001)
        else:
            status, score = "low", 0.0
        return {"status": status, "score": round(max(0.0, min(1.0, score)), 3), "age_seconds": round(age, 1)}

    def confidence_summary(self, now: float | None = None) -> str:
        names = ("pixel", "music", "level", "difficulty", "celestial")
        return " · ".join(f"{name.title()}: {self.confidence(name, now)['status'].upper()}" for name in names)

    def expire_stale(self, now: float | None = None) -> list[str]:
        """Expire stale observations; returns the signal names that were cleared."""
        current = time.time() if now is None else now
        expired: list[str] = []
        pixel_age = self.confidence("pixel", current)["age_seconds"]
        if pixel_age is not None and pixel_age > self.STALE_AFTER_SECONDS["pixel"]:
            if self.state.phase != "Lobby":
                self.state.phase = "Lobby"
                expired.append("pixel")

        level_age = self.confidence("level", current)["age_seconds"]
        if level_age is not None and level_age > self.STALE_AFTER_SECONDS["level"]:
            self.state.level = "No level detected"
            self.state.level_number = None
            self.state.level_updated = None
            expired.append("level")
            self._transition("Level signal expired; level-bound rules now require fresh telemetry")

        difficulty_age = self.confidence("difficulty", current)["age_seconds"]
        if difficulty_age is not None and difficulty_age > self.STALE_AFTER_SECONDS["difficulty"]:
            self.state.difficulty = None
            self.state.difficulty_updated = None
            expired.append("difficulty")
            self._transition("Difficulty signal expired")

        celestial_age = self.confidence("celestial", current)["age_seconds"]
        if celestial_age is not None and celestial_age > self.STALE_AFTER_SECONDS["celestial"]:
            self.state.celestial_encounter = None
            self.state.celestial_fight = False
            self.state.celestial_updated = None
            expired.append("celestial")
            self._transition("Celestial signal expired")
        return expired

    def reset_session(self, session_id: str | None = None) -> CombinedState:
        self.state.phase = "Lobby"
        self.state.pixel_updated = None
        self.state.in_final_stand = False
        self.state.music = "No Final Stand identifier detected"
        self.state.level = "No level detected"
        self.state.level_number = None
        self.state.log_updated = None
        self.state.level_updated = None
        self.state.difficulty = None
        self.state.difficulty_updated = None
        self.state.celestial_encounter = None
        self.state.celestial_fight = False
        self.state.celestial_updated = None
        self.state.session_id = session_id
        self._transition("Log session reset")
        return self.state

    def age_label(self, timestamp: float | None) -> str:
        if timestamp is None:
            return "No reading yet"
        age = max(0, int(time.time() - timestamp))
        return "Just now" if age < 3 else f"{age}s ago"
