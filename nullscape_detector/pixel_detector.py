from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Callable

from .config import PHASES


@dataclass(frozen=True)
class PixelReading:
    x: int | None
    y: int | None
    rgb: tuple[int, int, int] | None
    phase: str | None
    within_tolerance: bool
    timestamp: float
    error: str | None = None


def match_rgb(rgb: tuple[int, int, int], target: list[int] | tuple[int, int, int] | None, tolerance: int) -> bool:
    if target is None:
        return False
    return all(abs(int(actual) - int(expected)) <= tolerance for actual, expected in zip(rgb, target))


def identify_phase(rgb: tuple[int, int, int], colors: dict, tolerances: dict) -> str | None:
    matches = [
        phase for phase in PHASES
        if match_rgb(rgb, colors.get(phase), int(tolerances.get(phase, 18)))
    ]
    # Ambiguous overlapping color ranges are deliberately not guessed.
    return matches[0] if len(matches) == 1 else None


class PixelMonitor:
    def __init__(self, config: dict, callback: Callable[[str, object], None]):
        self.config = config
        self.callback = callback
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def update_config(self, config: dict) -> None:
        self.config = config

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="PixelMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        try:
            import mss
        except ImportError:
            self.callback("pixel", PixelReading(None, None, None, None, False, time.time(),
                                                  "Missing dependency: install requirements.txt"))
            return
        stable_phase = None
        pending_phase = None
        pending_count = 0
        with mss.mss() as capture:
            while not self._stop.is_set():
                cfg = self.config.get("pixel", {})
                x, y = cfg.get("x"), cfg.get("y")
                if not isinstance(x, int) or not isinstance(y, int):
                    self.callback("pixel", PixelReading(None, None, None, None, False, time.time(),
                                                          "Choose a pixel in Calibrate pixel"))
                    self._stop.wait(0.5)
                    continue
                try:
                    shot = capture.grab({"left": x, "top": y, "width": 1, "height": 1})
                    rgb = tuple(shot.pixel(0, 0)[:3])
                    phase = identify_phase(rgb, cfg.get("colors", {}), cfg.get("tolerances", {}))
                    if phase == pending_phase and phase is not None:
                        pending_count += 1
                    else:
                        pending_phase, pending_count = phase, 1 if phase else 0
                    required = int(cfg.get("stable_samples", 3))
                    if phase is not None and pending_count >= required:
                        stable_phase = phase
                    elif phase is None:
                        stable_phase = None
                    self.callback("pixel", PixelReading(x, y, rgb, stable_phase, phase is not None, time.time()))
                except Exception as exc:
                    self.callback("pixel", PixelReading(x, y, None, None, False, time.time(), str(exc)))
                self._stop.wait(float(cfg.get("poll_interval", 0.15)))
