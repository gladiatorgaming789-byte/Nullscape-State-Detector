from __future__ import annotations

from dataclasses import dataclass
import json
import re

# Match the exact category. This deliberately excludes DFLog::CreatorOutput
# and FLog::CreatorWarning, which are different Roblox log channels.
_CREATOR_OUTPUT_RE = re.compile(r"(?<![A-Za-z0-9_])\\[FLog::CreatorOutput\\]\\s*(.*)$")
_LEVEL_RE = re.compile(r"^Level\\s+(\\d+)$", re.IGNORECASE)
_BLOXSTRAP_MARKER = "[BloxstrapRPC]"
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
    match = _CREATOR_OUTPUT_RE.search(line.rstrip("\\r\\n"))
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


def parse_bloxstrap_level(line: str) -> int | None:
    """Read a numeric Level value from a CreatorOutput BloxstrapRPC message.

    Malformed JSON, unrelated RPC commands, and non-Level states are ignored.
    """
    message = parse_creator_output(line)
    if not message:
        return None
    marker_index = message.find(_BLOXSTRAP_MARKER)
    if marker_index < 0:
        return None
    payload = message[marker_index + len(_BLOXSTRAP_MARKER):].strip()
    try:
        rpc = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(rpc, dict) or rpc.get("command") != "SetRichPresence":
        return None
    data = rpc.get("data")
    if not isinstance(data, dict):
        return None
    state = data.get("state")
    if not isinstance(state, str):
        return None
    match = _LEVEL_RE.fullmatch(state.strip())
    return int(match.group(1)) if match else None
