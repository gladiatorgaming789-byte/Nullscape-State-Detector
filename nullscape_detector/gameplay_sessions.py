from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import uuid
from typing import Any


PHASES = ("Regular Round", "Collapse", "Collecting Pylons")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GameplaySessionStore:
    """Persist gameplay sessions inferred from level + difficulty rich presence.

    A Roblox log connection is not itself a gameplay session. A session starts
    only after both a valid level and difficulty have been observed. Log loss
    and app shutdown end a record as unconfirmed, never as a proven game exit.
    """

    VERSION = 2
    RECONNECT_GRACE_SECONDS = 120

    def __init__(self, path: Path, limit: int = 500):
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self._lock = threading.RLock()
        self.last_error: str | None = None
        self._sessions: list[dict[str, Any]] = []
        self._active: dict[str, Any] | None = None
        self._level: int | None = None
        self._difficulty: str | None = None
        self._connected = False
        self._last_disconnect_at: float | None = None
        self._last_log_token: str | None = None
        self._disconnect_context: tuple[int | None, str | None] | None = None
        self._reconnect_pending = False
        self._seen_level_after_connect = False
        self._seen_difficulty_after_connect = False
        self._load()

    @property
    def sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._copy_session(s) for s in self._sessions]

    @property
    def active_session(self) -> dict[str, Any] | None:
        with self._lock:
            return self._copy_session(self._active) if self._active else None

    @staticmethod
    def _copy_session(session: dict[str, Any]) -> dict[str, Any]:
        copied = dict(session)
        copied["phase_seconds"] = dict(session.get("phase_seconds", {}))
        copied["phase_counts"] = dict(session.get("phase_counts", {}))
        copied["difficulty_history"] = [dict(item) for item in session.get("difficulty_history", [])]
        copied["level_history"] = [dict(item) for item in session.get("level_history", [])]
        copied["celestial_encounter_history"] = [dict(item) for item in session.get("celestial_encounter_history", [])]
        copied["events"] = [dict(event) for event in session.get("events", [])]
        return copied

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            raw = payload.get("sessions", []) if isinstance(payload, dict) else []
            if isinstance(raw, list):
                self._sessions = [s for s in raw if isinstance(s, dict) and isinstance(s.get("id"), str)][-self.limit:]
            active = payload.get("active") if isinstance(payload, dict) else None
            if isinstance(active, dict) and isinstance(active.get("id"), str):
                self._active = active
        except (OSError, ValueError, TypeError):
            self._sessions = []
        # A process restart cannot prove that a previous game ended normally.
        if self._active is not None:
            self._active["active"] = False
            self._active["complete"] = False
            self._active["end_reason"] = "Application restarted; gameplay end unconfirmed"
            self._active["ended_at"] = self._active.get("last_updated") or _now_iso()
            self._active["last_phase"] = None
            self._active["last_phase_at"] = None
            self._sessions.append(self._active)
            self._sessions = self._sessions[-self.limit:]
            self._active = None
        for session in self._sessions:
            if session.get("active"):
                session["active"] = False
                session["complete"] = False
                session["end_reason"] = "Application restarted; gameplay end unconfirmed"
                session["ended_at"] = session.get("last_updated") or _now_iso()
                session["last_phase"] = None
                session["last_phase_at"] = None
        if any(s.get("end_reason") == "Application restarted; gameplay end unconfirmed" for s in self._sessions):
            self._save_locked()

    def _save_locked(self) -> None:
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        data = {"version": self.VERSION, "sessions": self._sessions, "active": self._active}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with temp.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
            temp.replace(self.path)
            self.last_error = None
        except OSError as exc:
            self.last_error = str(exc)
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def _event(self, name: str, details: str = "", now: str | None = None) -> None:
        if self._active is None:
            return
        self._active["events"].append({
            "timestamp": now or _now_iso(),
            "event": str(name)[:120],
            "details": str(details)[:500],
        })
        self._active["events"] = self._active["events"][-1000:]
        self._touch()

    def _touch(self) -> None:
        if self._active is not None:
            self._active["last_updated"] = _now_iso()

    def _start(self, now_epoch: float | None = None) -> None:
        now = _now_iso()
        self._active = {
            "id": uuid.uuid4().hex,
            "started_at": now,
            "ended_at": None,
            "last_updated": now,
            "active": True,
            "complete": False,
            "end_reason": None,
            "start_level": self._level,
            "end_level": self._level,
            "current_level": self._level,
            "difficulty": self._difficulty,
            "difficulty_history": [{"timestamp": now, "value": self._difficulty}],
            "level_history": [{"timestamp": now, "value": self._level}],
            "min_level": self._level,
            "max_level": self._level,
            "celestial_encounter_history": [],
            "celestial_fight_count": 0,
            "celestial_fight_seconds": 0.0,
            "celestial_fight_active": False,
            "celestial_fight_started_at": None,
            "celestial_fight_started_epoch": None,
            "phase_seconds": {phase: 0.0 for phase in PHASES},
            "phase_counts": {phase: 0 for phase in PHASES},
            "last_phase": None,
            "last_phase_at": now_epoch,
            "final_stand_entries": 0,
            "in_final_stand": False,
            "events": [],
            "log_tokens": [self._last_log_token] if self._last_log_token else [],
        }
        self._event("Gameplay session started", f"Level {self._level} · {self._difficulty}", now)

    def _finish(self, reason: str, complete: bool = False, now_epoch: float | None = None) -> None:
        if self._active is None:
            return
        self._accumulate_phase(now_epoch)
        self._close_celestial_fight(now_epoch, confirmed=False)
        self._active["active"] = False
        self._active["complete"] = bool(complete)
        self._active["end_reason"] = reason
        self._active["ended_at"] = _now_iso()
        self._active["end_level"] = self._active.get("current_level")
        self._active["last_phase"] = None
        self._active["last_phase_at"] = None
        self._sessions.append(self._active)
        self._sessions = self._sessions[-self.limit:]
        self._active = None
        self._save_locked()

    def _accumulate_phase(self, now_epoch: float | None = None) -> None:
        if self._active is None or self._active.get("last_phase") is None:
            return
        started = self._active.get("last_phase_at")
        if started is None:
            return
        import time
        end = time.time() if now_epoch is None else now_epoch
        elapsed = max(0.0, end - float(started))
        phase = self._active["last_phase"]
        self._active["phase_seconds"][phase] = round(
            float(self._active["phase_seconds"].get(phase, 0.0)) + elapsed, 2
        )
        self._active["last_phase_at"] = end

    def _maybe_start(self) -> None:
        if self._active is None and self._connected and self._level is not None and self._difficulty:
            self._start()

    def on_log_connected(self, token: str | None, now_epoch: float | None = None) -> None:
        with self._lock:
            import time
            now = time.time() if now_epoch is None else now_epoch
            if self._connected and token == self._last_log_token:
                return
            can_reconnect = (
                self._active is not None
                and self._last_disconnect_at is not None
                and now - self._last_disconnect_at <= self.RECONNECT_GRACE_SECONDS
            )
            if self._active is not None and not can_reconnect:
                self._finish("Log session changed; gameplay end unconfirmed", now_epoch=now)
            if not can_reconnect:
                self._level = None
                self._difficulty = None
            self._connected = True
            self._last_disconnect_at = None
            self._last_log_token = token
            self._seen_level_after_connect = False
            self._seen_difficulty_after_connect = False
            self._reconnect_pending = bool(can_reconnect)
            if not self._reconnect_pending:
                self._disconnect_context = None
            self._save_locked()

    def _resolve_reconnect(self) -> None:
        if not self._reconnect_pending or not (self._seen_level_after_connect and self._seen_difficulty_after_connect):
            return
        if self._active is not None and (self._level, self._difficulty) == self._disconnect_context:
            if self._last_log_token and self._last_log_token not in self._active["log_tokens"]:
                self._active["log_tokens"].append(self._last_log_token)
            self._event("Roblox log reconnected", "Gameplay session continued")
        elif self._active is not None:
            self._finish("Log session changed; gameplay end unconfirmed")
        self._reconnect_pending = False
        self._disconnect_context = None
        self._maybe_start()
        self._save_locked()

    def on_log_disconnected(self, reason: str = "Roblox log disconnected", now_epoch: float | None = None) -> None:
        with self._lock:
            self._connected = False
            import time
            self._last_disconnect_at = time.time() if now_epoch is None else now_epoch
            if self._active is not None:
                self._event("Log disconnected", reason)
                self._disconnect_context = (self._active.get("current_level"), self._active.get("difficulty"))
                self._close_celestial_fight(now_epoch, confirmed=False)
                self._accumulate_phase(now_epoch)
                self._active["last_phase"] = None
                self._active["last_phase_at"] = None
            self._save_locked()

    def on_level(self, level: int | None) -> None:
        with self._lock:
            previous = self._level
            self._level = level
            if self._connected and level is not None:
                self._seen_level_after_connect = True
            if self._active is not None and self._connected and not self._reconnect_pending and level is not None and level != previous:
                self._close_celestial_fight(confirmed=False)
                now = _now_iso()
                self._active["current_level"] = level
                self._active["end_level"] = level
                self._active["min_level"] = min(int(self._active.get("min_level", level)), level)
                self._active["max_level"] = max(int(self._active.get("max_level", level)), level)
                self._active["level_history"].append({"timestamp": now, "value": level})
                self._active["in_final_stand"] = False
                self._event("Level changed", f"Level {previous} → Level {level}", now)
            if self._reconnect_pending:
                self._resolve_reconnect()
            else:
                self._maybe_start()
            self._save_locked()

    def on_difficulty(self, difficulty: str | None) -> None:
        with self._lock:
            previous = self._difficulty
            self._difficulty = difficulty
            if self._connected and difficulty:
                self._seen_difficulty_after_connect = True
            if self._active is not None and self._connected and not self._reconnect_pending and difficulty and difficulty != previous:
                now = _now_iso()
                self._active["difficulty"] = difficulty
                self._active["difficulty_history"].append({"timestamp": now, "value": difficulty})
                self._event("Difficulty changed", f"{previous or 'Unknown'} → {difficulty}", now)
            if self._reconnect_pending:
                self._resolve_reconnect()
            else:
                self._maybe_start()
            self._save_locked()

    def on_phase(self, phase: str | None, now_epoch: float | None = None) -> None:
        if phase not in PHASES:
            return
        with self._lock:
            if self._active is None:
                return
            if self._active.get("last_phase") == phase:
                return
            self._accumulate_phase(now_epoch)
            self._active["last_phase"] = phase
            phase_counts = self._active.setdefault("phase_counts", {name: 0 for name in PHASES})
            phase_counts[phase] = int(phase_counts.get(phase, 0)) + 1
            if now_epoch is None:
                import time
                now_epoch = time.time()
            self._active["last_phase_at"] = now_epoch
            self._event("Phase changed", phase)
            self._save_locked()

    def on_final_stand(self, identifier: str) -> None:
        with self._lock:
            if self._active is None or self._active.get("in_final_stand"):
                return
            self._active["in_final_stand"] = True
            self._active["final_stand_entries"] += 1
            self._event("Final Stand entered", identifier)
            self._save_locked()

    def on_celestial_encounter(self, encounter: int, details: str = "") -> None:
        if type(encounter) is not int or not 1 <= encounter <= 5:
            return
        with self._lock:
            if self._active is None:
                return
            history = self._active.setdefault("celestial_encounter_history", [])
            if history and history[-1].get("value") == encounter:
                return
            now = _now_iso()
            history.append({"timestamp": now, "value": encounter, "details": str(details)[:240]})
            self._event("Celestial encounter detected", f"Encounter {encounter} · {details}", now)
            self._save_locked()

    def _close_celestial_fight(self, now_epoch: float | None = None, confirmed: bool = True) -> None:
        if self._active is None or not self._active.get("celestial_fight_active"):
            return
        import time
        end = time.time() if now_epoch is None else now_epoch
        started = self._active.get("celestial_fight_started_epoch")
        if started is not None:
            elapsed = max(0.0, end - float(started))
            self._active["celestial_fight_seconds"] = round(
                float(self._active.get("celestial_fight_seconds", 0.0)) + elapsed, 2
            )
        self._active["celestial_fight_active"] = False
        self._active["celestial_fight_started_at"] = None
        self._active["celestial_fight_started_epoch"] = None
        if not confirmed:
            self._event("Celestial fight timing ended", "Fight end was not confirmed")

    def on_celestial_fight(self, active: bool | None, details: str = "", now_epoch: float | None = None) -> None:
        with self._lock:
            if self._active is None:
                return
            if active is True:
                if self._active.get("celestial_fight_active"):
                    return
                import time
                started_epoch = time.time() if now_epoch is None else now_epoch
                self._active["celestial_fight_active"] = True
                self._active["celestial_fight_count"] = int(self._active.get("celestial_fight_count", 0)) + 1
                self._active["celestial_fight_started_at"] = _now_iso()
                self._active["celestial_fight_started_epoch"] = started_epoch
                self._event("Celestial fight started", details or "Fight start marker detected")
            elif active is False:
                if not self._active.get("celestial_fight_active"):
                    return
                self._close_celestial_fight(now_epoch, confirmed=True)
                self._event("Celestial fight ended", details or "Fight end marker detected")
            else:
                if not self._active.get("celestial_fight_active"):
                    return
                self._close_celestial_fight(now_epoch, confirmed=False)
            self._save_locked()

    def on_event(self, event: str, details: str = "") -> None:
        with self._lock:
            if self._active is not None:
                self._event(event, details)
                self._save_locked()

    def close_current(self, reason: str = "Monitoring stopped", now_epoch: float | None = None) -> None:
        with self._lock:
            self._connected = False
            self._finish(f"{reason}; gameplay end unconfirmed", now_epoch=now_epoch)
            self._disconnect_context = None
            self._reconnect_pending = False
            self._save_locked()
