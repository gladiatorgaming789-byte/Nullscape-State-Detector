from __future__ import annotations

from dataclasses import dataclass
import json
import re

_CREATOR_OUTPUT_RE = re.compile(r"(?<![A-Za-z0-9_])\\[FLog::CreatorOutput\\]\\s*(.*)$")
_LEVEL_RE = re.compile(r"^Level\\s+(\\d+)$", re.IGNORECASE)
_DIFFICULTY_RE = re.compile(r"^Nullscape\\s*-\\s*(.+?)\\s+Multiplayer$", re.IGNORECASE)
_BLOXSTRAP_MARKER = "[BloxstrapRPC]"
CELESTIAL_FIGHT_START_LINE = "YOU SHALL WILT IN THIS DANCE WITH ME."
IDENTIFIERS = {
    "FindYourFlame": "Final Stand (levels 15–29)",
    "ItDoesntEndHere": "Final Stand (level 30+)",
}


@dataclass(frozen=True)
class MusicMatch:
    identifier: str
    label: str


def parse_creator_output(line: str) -> str | None:
    match = _CREATOR_OUTPUT_RE.search(line.rstrip("\\r\\n"))
    return match.group(1).strip() if match else None


def identify_final_stand(line: str) -> MusicMatch | None:
    message = parse_creator_output(line)
    if not message:
        return None
    for identifier, label in IDENTIFIERS.items():
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", message):
            return MusicMatch(identifier, label)
    return None


def identifies_celestial_fight_start(line: str) -> bool:
    """Return true only for the final pre-fight dialogue line in CreatorOutput."""
    message = parse_creator_output(line)
    if not message:
        return False
    # Roblox prefixes the dialogue with a changing Lua table address. Match
    # the dialogue suffix, not the unstable pointer or unrelated chatter.
    dialogue = message.rsplit(" ", 1)[-1] if message.endswith(CELESTIAL_FIGHT_START_LINE) else message
    return dialogue.casefold().endswith(CELESTIAL_FIGHT_START_LINE.casefold())


def _parse_bloxstrap_data(line: str) -> dict | None:
    message = parse_creator_output(line)
    if not message:
        return None
    marker_index = message.find(_BLOXSTRAP_MARKER)
    if marker_index < 0:
        return None
    try:
        rpc = json.loads(message[marker_index + len(_BLOXSTRAP_MARKER):].strip())
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(rpc, dict) or rpc.get("command") != "SetRichPresence":
        return None
    data = rpc.get("data")
    return data if isinstance(data, dict) else None


def parse_bloxstrap_level(line: str) -> int | None:
    data = _parse_bloxstrap_data(line)
    state = data.get("state") if data else None
    if not isinstance(state, str):
        return None
    match = _LEVEL_RE.fullmatch(state.strip())
    return int(match.group(1)) if match else None


def parse_bloxstrap_difficulty(line: str) -> str | None:
    """Extract difficulty from details like 'Nullscape - Casual Multiplayer'."""
    data = _parse_bloxstrap_data(line)
    details = data.get("details") if data else None
    if not isinstance(details, str):
        return None
    match = _DIFFICULTY_RE.fullmatch(details.strip())
    if not match:
        return None
    difficulty = match.group(1).strip()
    return difficulty if difficulty and len(difficulty) <= 80 else None
