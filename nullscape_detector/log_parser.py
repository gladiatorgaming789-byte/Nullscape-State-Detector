from __future__ import annotations

from dataclasses import dataclass
import re

# Match the exact category. This deliberately excludes DFLog::CreatorOutput
# and FLog::CreatorWarning, which are different Roblox log channels.
_CREATOR_OUTPUT_RE = re.compile(r"(?<![A-Za-z0-9_])\[FLog::CreatorOutput\]\s*(.*)$")
IDENTIFIERS = {
    "FindYourFlame": "Final Stand (levels 15–29)",
    "ItDoesntEndHere": "Final Stand (level 30+)",
}


@dataclass(frozen=True)
class MusicMatch:
    identifier: str
    label: str


def parse_creator_output(line: str) -> str | None:
    """Return the payload from an exact [FLog::CreatorOutput] log entry."""
    match = _CREATOR_OUTPUT_RE.search(line.rstrip("\r\n"))
    if match is None:
        return None
    return match.group(1).strip()


def identify_final_stand(line: str) -> MusicMatch | None:
    message = parse_creator_output(line)
    if not message:
        return None
    for identifier, label in IDENTIFIERS.items():
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", message):
            return MusicMatch(identifier, label)
    return None
