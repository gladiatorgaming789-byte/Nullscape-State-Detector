from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "config.json"
PHASES = ("Regular Round", "Collapse", "Collecting Pylons")
LOBBY_PHASE = "Lobby"


def default_config() -> dict[str, Any]:
    candidates: list[str] = []
    local = os.environ.get("LOCALAPPDATA")
    home = os.environ.get("USERPROFILE")
    if local:
        candidates.append(str(Path(local) / "Roblox" / "logs"))
    if home:
        candidates.append(str(Path(home) / "AppData" / "Local" / "Roblox" / "logs"))
    return {
        "version": 1,
        "log_folders": list(dict.fromkeys(candidates)),
        "music_rules": [],
        "audio_fallback": "disabled",
        "vlc_path": "",
        "theme": "light",
        "pixel": {
            "x": None,
            "y": None,
            "poll_interval": 0.15,
            "stable_samples": 3,
            "colors": {phase: None for phase in PHASES},
            "tolerances": {phase: 18 for phase in PHASES},
        },
    }


def _valid_rgb(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in value)
    )


def validate_config(raw: Any) -> dict[str, Any]:
    base = default_config()
    if not isinstance(raw, dict):
        return base
    folders = raw.get("log_folders", base["log_folders"])
    if isinstance(folders, list):
        base["log_folders"] = list(dict.fromkeys(str(p) for p in folders if isinstance(p, str) and p.strip()))
    fallback = raw.get("audio_fallback", "disabled")
    base["audio_fallback"] = fallback if fallback in ("disabled", "vlc") else "disabled"
    theme = raw.get("theme", "light")
    base["theme"] = theme if theme in ("light", "dark") else "light"
    vlc_path = raw.get("vlc_path", "")
    base["vlc_path"] = vlc_path.strip()[:2048] if isinstance(vlc_path, str) else ""
    raw_rules = raw.get("music_rules", [])
    if isinstance(raw_rules, list):
        clean_rules = []
        seen_ids = set()
        for item in raw_rules[:100]:
            if not isinstance(item, dict):
                continue
            rule_id = item.get("id")
            if isinstance(rule_id, str):
                rule_id = rule_id.strip()
            name = item.get("name")
            audio_path = item.get("audio_path")
            if not isinstance(rule_id, str) or not rule_id.strip() or rule_id in seen_ids:
                continue
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
                continue
            if not isinstance(audio_path, str) or not audio_path.strip() or len(audio_path) > 2048:
                continue
            final_stand = item.get("final_stand", "any")
            if not isinstance(final_stand, str):
                continue
            if final_stand not in ("any", "yes", "no"):
                final_stand = "any"
            difficulty = item.get("difficulty", "")
            if not isinstance(difficulty, str):
                difficulty = ""
            difficulty = difficulty.strip()[:80]
            phase = item.get("phase", "any")
            if phase != "any" and phase not in (LOBBY_PHASE,) + PHASES:
                phase = "any"
            min_level = item.get("min_level")
            max_level = item.get("max_level")
            if isinstance(min_level, bool) or not isinstance(min_level, int) or min_level < 1:
                min_level = None
            if isinstance(max_level, bool) or not isinstance(max_level, int) or max_level < 1:
                max_level = None
            if min_level is not None and max_level is not None and min_level > max_level:
                min_level, max_level = None, None
            collapse_time_ms = item.get("collapse_time_ms")
            if (isinstance(collapse_time_ms, bool) or not isinstance(collapse_time_ms, int)
                    or not 1000 <= collapse_time_ms <= 86_399_000):
                collapse_time_ms = None
            encounter = item.get("celestial_encounter")
            if type(encounter) is not int or encounter not in range(1, 6):
                encounter = None
            fight = item.get("celestial_fight", "any")
            if fight not in ("any", "yes", "no"):
                fight = "any"
            priority = item.get("priority", 0)
            if isinstance(priority, bool) or not isinstance(priority, int):
                priority = 0
            priority = min(1000, max(-1000, priority))
            match_mode = item.get("match_mode", "all")
            if match_mode not in ("all", "any"):
                match_mode = "all"
            raw_exclusions = item.get("exclude_conditions", {})
            if not isinstance(raw_exclusions, dict):
                raw_exclusions = {}
            excluded_final = raw_exclusions.get("final_stand")
            if excluded_final not in ("yes", "no"):
                excluded_final = "any"
            excluded_difficulty = raw_exclusions.get("difficulty", "")
            if not isinstance(excluded_difficulty, str):
                excluded_difficulty = ""
            excluded_phase = raw_exclusions.get("phase", "any")
            if excluded_phase != "any" and excluded_phase not in (LOBBY_PHASE,) + PHASES:
                excluded_phase = "any"
            excluded_encounter = raw_exclusions.get("celestial_encounter")
            if type(excluded_encounter) is not int or excluded_encounter not in range(1, 6):
                excluded_encounter = None
            excluded_fight = raw_exclusions.get("celestial_fight", "any")
            if excluded_fight not in ("any", "yes", "no"):
                excluded_fight = "any"
            clean_rules.append({
                "id": rule_id,
                "name": name.strip(),
                "priority": priority,
                "match_mode": match_mode,
                "exclude_conditions": {
                    "final_stand": excluded_final,
                    "difficulty": excluded_difficulty.strip()[:80],
                    "phase": excluded_phase,
                    "celestial_encounter": excluded_encounter,
                    "celestial_fight": excluded_fight,
                },
                "audio_path": audio_path.strip(),
                "enabled": item.get("enabled") is not False,
                "final_stand": final_stand,
                "celestial_encounter": encounter,
                "celestial_fight": fight,
                "difficulty": difficulty,
                "min_level": min_level,
                "max_level": max_level,
                "collapse_time_ms": collapse_time_ms,
                "phase": phase,
                "include_lobby": item.get("include_lobby") is True,
                "stop_on_exit": item.get("stop_on_exit") is not False,
                "loop": item.get("loop") is not False,
            })
            seen_ids.add(rule_id)
        base["music_rules"] = clean_rules
    pixel = raw.get("pixel", {})
    if not isinstance(pixel, dict):
        pixel = {}
    x, y = pixel.get("x"), pixel.get("y")
    base["pixel"]["x"] = x if isinstance(x, int) and not isinstance(x, bool) else None
    base["pixel"]["y"] = y if isinstance(y, int) and not isinstance(y, bool) else None
    try:
        interval = float(pixel.get("poll_interval", 0.15))
        base["pixel"]["poll_interval"] = min(2.0, max(0.05, interval))
    except (TypeError, ValueError):
        pass
    try:
        samples = int(pixel.get("stable_samples", 3))
        base["pixel"]["stable_samples"] = min(20, max(1, samples))
    except (TypeError, ValueError):
        pass
    colors = pixel.get("colors", {})
    tolerances = pixel.get("tolerances", {})
    for phase in PHASES:
        color = colors.get(phase) if isinstance(colors, dict) else None
        base["pixel"]["colors"][phase] = list(color) if _valid_rgb(color) else None
        tolerance = tolerances.get(phase, 18) if isinstance(tolerances, dict) else 18
        try:
            base["pixel"]["tolerances"][phase] = min(100, max(0, int(tolerance)))
        except (TypeError, ValueError):
            pass
    return base


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return validate_config(json.load(handle))
    except (OSError, json.JSONDecodeError):
        return default_config()


def save_config(config: dict[str, Any], path: Path = CONFIG_PATH) -> None:
    clean = validate_config(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(clean, handle, indent=2)
        handle.write("\n")
    temporary.replace(path)
