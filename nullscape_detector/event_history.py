from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import threading
import uuid
from typing import Any


class EventHistory:
    """Small, persistent event journal with bounded history and safe writes."""

    VERSION = 1

    def __init__(self, path: Path, limit: int = 2000):
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self._lock = threading.RLock()
        self._events: list[dict[str, Any]] = []
        self.load()

    @property
    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._events]

    def load(self) -> None:
        with self._lock:
            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    payload = json.load(handle)
                raw_events = payload.get("events", []) if isinstance(payload, dict) else []
                if not isinstance(raw_events, list):
                    raw_events = []
                cleaned = []
                for item in raw_events:
                    if not isinstance(item, dict):
                        continue
                    if not all(isinstance(item.get(key), str) for key in ("id", "timestamp", "category", "event", "details")):
                        continue
                    session = item.get("session_id")
                    if session is not None and not isinstance(session, str):
                        session = None
                    cleaned.append({
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "category": item["category"],
                        "event": item["event"],
                        "details": item["details"],
                        "session_id": session,
                    })
                self._events = cleaned[-self.limit:]
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                self._events = []

    def add(self, category: str, event: str, details: str = "", session_id: str | None = None) -> dict[str, Any]:
        if category not in {"Phase", "Final Stand", "Celestial Fight", "Level", "Difficulty", "Connection", "Scenario"}:
            raise ValueError(f"Unsupported event category: {category}")
        entry = {
            "id": uuid.uuid4().hex,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "category": category,
            "event": str(event)[:120],
            "details": str(details)[:500],
            "session_id": session_id if isinstance(session_id, str) else None,
        }
        with self._lock:
            self._events.append(entry)
            self._events = self._events[-self.limit:]
            self._save_locked()
        return dict(entry)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._save_locked()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = {"version": self.VERSION, "events": self._events}
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        temporary.replace(self.path)
