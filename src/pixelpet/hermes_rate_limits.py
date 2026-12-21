from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

from .assistant_state import RateLimits, StatusSnapshot
from .codex_rate_limits import LimitSample, LimitWindow
from .codex_state import parse_time_ms
from .status import Status


def parse_usage(data: dict) -> LimitSample | None:
    windows = {}
    for window in data.get("windows", []):
        label = str(window.get("label", "")).lower()
        minutes = {"session": 300, "5h": 300, "5 hour": 300,
                   "weekly": 10080, "7d": 10080}.get(label)
        used = window.get("used_percent")
        if minutes is None or type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
            continue
        reset = parse_time_ms(window.get("resets_at"))
        windows[minutes] = LimitWindow(float(used), minutes, reset / 1000 if reset else None)
    if not windows:
        return None
    return LimitSample(parse_time_ms(data.get("fetched_at")) or 0, windows.get(300), windows.get(10080))


class HermesRateLimitReader:
    """Ask Hermes for Codex account usage using its own credentials."""

    def __init__(self, home: Path) -> None:
        self.home = home.expanduser()
        self._sample: LimitSample | None = None
        self._next_fetch = 0.0

    def current_status(self) -> StatusSnapshot:
        now = time.monotonic()
        if now >= self._next_fetch:
            self._next_fetch = now + 60
            command = shutil.which("hermes") or str(Path.home() / ".local/bin/hermes")
            try:
                result = subprocess.run(
                    [command, "usage", "--provider", "openai-codex", "--json"],
                    env={**os.environ, "HERMES_HOME": str(self.home)},
                    capture_output=True, text=True, timeout=15, check=True,
                )
                sample = parse_usage(json.loads(result.stdout))
                if sample is not None:
                    self._sample = sample
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
                pass
        limits = self._sample.display(time.time()) if self._sample else RateLimits()
        return StatusSnapshot(Status.IDLE, limits.summary(), backend="hermes", rate_limits=limits)
