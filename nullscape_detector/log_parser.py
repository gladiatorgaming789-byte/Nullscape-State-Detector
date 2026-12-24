from __future__ import annotations

from dataclasses import dataclass
import re

CREATOR_MARKER = "FLog::CreatorOutput"
IDENTIFIERS = {
    "FindYourFlame": "Final Stand (levels 15–29)",
    "ItDoesntEndHere": "Final Stand (level 30+)",
}


@dataclass(frozen=True)
class MusicMatch:
    identifier: str
    label: str


def parse_creator_output(line: str) -> str | None:
    marker = line.find(CREATOR_MARKER)
    if marker < 0:
        return None
    # Roblox prefixes log lines with bracketed metadata. Keep only the payload
    # following the creator-output marker and its closing bracket.
    close = line.find("]", marker)
    if close < 0:
        return None
    return line[close + 1 :].strip()


def identify_final_stand(line: str) -> MusicMatch | None:
    message = parse_creator_output(line)
    if not message:
        return None
    for identifier, label in IDENTIFIERS.items():
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", message):
            return MusicMatch(identifier, label)
    return None
