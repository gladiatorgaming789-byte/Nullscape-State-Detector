from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "config.json"
PHASES = ("Regular Round", "Collapse", "Collecting Pylons")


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
