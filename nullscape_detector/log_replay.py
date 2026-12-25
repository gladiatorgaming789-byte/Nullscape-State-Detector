from __future__ import annotations

from pathlib import Path
from typing import Any

from .log_monitor import RobloxLogMonitor


MAX_REPLAY_FILE_BYTES = 64 * 1024 * 1024


def replay_log_file(path: str | Path) -> dict[str, Any]:
    """Replay a saved Roblox log through the same parser and event pipeline.

    Replay uses an isolated monitor instance and never mutates the live detector,
    its active session, or the source file. Files are size-limited because the
    monitor intentionally buffers complete lines before processing them.
    """
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Log file not found: {source}")
    size = source.stat().st_size
    if size > MAX_REPLAY_FILE_BYTES:
        raise ValueError(
            f"Replay file is {size / (1024 * 1024):.1f} MB; "
            f"the limit is {MAX_REPLAY_FILE_BYTES // (1024 * 1024)} MB."
        )

    captured: list[tuple[str, object]] = []
    monitor = RobloxLogMonitor([], lambda kind, value: captured.append((kind, value)))
    # Replay can use larger batches because it runs in a dedicated worker and
    # has no live UI polling deadline; parsing and event arbitration stay equal.
    monitor.MAX_LINES_PER_POLL = 2000
    monitor._switch_file(source, skip_existing=False)

    # Drain every character chunk and complete line without changing the live monitor.
    max_iterations = max(100, (size // monitor.MAX_CHARS_PER_POLL + 2) * 100)
    iterations = 0
    while iterations < max_iterations:
        before = (monitor._offset, len(monitor._pending_lines))
        monitor._read_new()
        iterations += 1
        after = (monitor._offset, len(monitor._pending_lines))
        if monitor._offset >= size and not monitor._pending_lines:
            break
        if before == after:
            break

    diagnostics = [
        value for kind, value in captured
        if kind == "diagnostic" and isinstance(value, dict)
        and value.get("category") in {"Detection", "Warning"}
    ]
    detections = [item for item in diagnostics if item.get("category") == "Detection"]
    return {
        "path": str(source),
        "bytes": size,
        "lines_processed": monitor.status.lines_processed,
        "pending_lines": monitor.status.pending_lines,
        "incomplete_trailing_line": bool(monitor._partial),
        "detections": detections,
        "diagnostics": diagnostics,
        "iterations": iterations,
    }
