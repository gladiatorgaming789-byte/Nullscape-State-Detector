from __future__ import annotations

from dataclasses import dataclass

from .config import LOBBY_PHASE, PHASES


@dataclass(frozen=True)
class ScenarioSnapshot:
    connected: bool
    phase: str | None
    level: int | None
    difficulty: str | None
    final_stand: bool
    celestial_encounter: int | None
    celestial_fight: bool
    headline: str
    label: str
    key: tuple


class ScenarioEngine:
    """Build a stable, human-readable combined scenario from independent signals.

    Gameplay phase defaults to Lobby until a known gameplay phase is detected.
    The key excludes timestamps so repeated telemetry does not create fake changes.
    """

    def __init__(self) -> None:
        self._previous: ScenarioSnapshot | None = None

    def reset(self) -> None:
        self._previous = None

    @property
    def current(self) -> ScenarioSnapshot | None:
        return self._previous

    @staticmethod
    def _clean_difficulty(value: str | None) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        return value[:80] if value else None

    def evaluate(
        self,
        *,
        connected: bool,
        phase: str | None,
        level: int | None,
        difficulty: str | None,
        final_stand: bool,
        celestial_encounter: int | None,
        celestial_fight: bool,
    ) -> tuple[ScenarioSnapshot, tuple[str, ...]]:
        connected = bool(connected)
        phase = phase if phase in PHASES or phase == LOBBY_PHASE else LOBBY_PHASE
        level = level if type(level) is int and level > 0 else None
        difficulty = self._clean_difficulty(difficulty)
        final_stand = bool(final_stand)
        celestial_encounter = (
            celestial_encounter
            if type(celestial_encounter) is int and 1 <= celestial_encounter <= 5
            else None
        )
        celestial_fight = bool(celestial_fight) and connected

        key = (
            connected, phase, level, difficulty, final_stand,
            celestial_encounter, celestial_fight,
        )

        if not connected:
            headline = "Disconnected"
            parts = []
        else:
            if celestial_fight:
                headline = "Celestial Fight"
            elif final_stand:
                headline = "Final Stand"
            elif phase:
                headline = phase
            elif level is not None or difficulty:
                headline = "Gameplay detected"
            else:
                headline = "Connected · waiting for game telemetry"

            parts: list[str] = []
            if phase and phase != headline:
                parts.append(phase)
            if final_stand and headline != "Final Stand":
                parts.append("Final Stand")
            if celestial_encounter is not None:
                parts.append(f"Celestial encounter {celestial_encounter}")
            if celestial_fight and headline != "Celestial Fight":
                parts.append("Celestial Fight")
            if level is not None:
                parts.append(f"Level {level}")
            if difficulty:
                parts.append(difficulty)

        label = headline if not parts else headline + "  ·  " + "  ·  ".join(parts)
        snapshot = ScenarioSnapshot(
            connected=connected,
            phase=phase,
            level=level,
            difficulty=difficulty,
            final_stand=final_stand,
            celestial_encounter=celestial_encounter,
            celestial_fight=celestial_fight,
            headline=headline,
            label=label,
            key=key,
        )

        changed_fields: tuple[str, ...] = ()
        if self._previous is not None and self._previous.key != key:
            names = (
                "connection", "phase", "level", "difficulty",
                "Final Stand", "Celestial encounter", "Celestial fight",
            )
            changed_fields = tuple(
                name for name, before, after in zip(names, self._previous.key, key)
                if before != after
            )
        self._previous = snapshot
        return snapshot, changed_fields
