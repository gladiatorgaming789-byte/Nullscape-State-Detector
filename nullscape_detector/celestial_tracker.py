from __future__ import annotations

import re

from .log_parser import parse_creator_output


_POINTER_RE = re.compile(r"^table:\s*0x[0-9a-f]+\s*", re.IGNORECASE)

# The first marker is deliberately later than the ambiguous opening fragment.
# Encounter 1 is provisional until its distinctive question is observed.
STAGE_MARKERS = (
    (1, "WERE YOU THE ONES TO WAKE ME?"),
    (2, "HAVE YOU NOT GOTTEN YOUR ANSWERS?"),
    (3, "NOTHING BUT INCESSANT NOISE."),
    (4, "YOU ARE A PLAGUE, LIKE THE REST OF THEM."),
    (5, "ENOUGH."),
)

FIGHT_START_MARKER = "YOU SHALL WILT IN THIS DANCE WITH ME."
FIGHT_END_MARKER = "YOU HOLD WHAT THAT FLOWER ROTTED WITHOUT,"


class CelestialEncounterTracker:
    """Track Celestial's dialogue progression within one Roblox log session."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.encounter: int = 0
        self.fight_state = "not_started"

    @staticmethod
    def _dialogue(line: str) -> str | None:
        message = parse_creator_output(line)
        if not message:
            return None
        message = _POINTER_RE.sub("", message).strip()
        return message.upper()

    def process(self, line: str) -> dict | None:
        dialogue = self._dialogue(line)
        if not dialogue:
            return None

        # Fight boundaries take precedence over generic encounter markers.
        if FIGHT_START_MARKER in dialogue and self.fight_state != "started":
            self.fight_state = "started"
            return {
                "kind": "fight",
                "state": "started",
                "label": "Celestial Fight started",
                "details": FIGHT_START_MARKER,
            }

        if FIGHT_END_MARKER in dialogue and self.fight_state == "started":
            self.fight_state = "ended"
            return {
                "kind": "fight",
                "state": "ended",
                "label": "Celestial Fight ended",
                "details": FIGHT_END_MARKER,
            }

        expected_encounter = self.encounter + 1
        if expected_encounter > len(STAGE_MARKERS):
            return None

        encounter, marker = STAGE_MARKERS[expected_encounter - 1]
        # Exact full-line matching plus strict progression prevents generic
        # dialogue from jumping directly to a later encounter.
        if dialogue != marker:
            return None
        self.encounter = encounter
        return {
            "kind": "encounter",
            "encounter": encounter,
            "label": f"Encounter {encounter}",
            "details": marker,
        }

            self.encounter = encounter
            return {
                "kind": "encounter",
                "encounter": encounter,
                "label": f"Encounter {encounter}",
                "details": marker,
            }
        return None
