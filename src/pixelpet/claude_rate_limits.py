from __future__ import annotations

import json
import math
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .assistant_state import RateLimits, StatusSnapshot
from .codex_rate_limits import LimitSample, LimitWindow
from .codex_state import as_dict, parse_time_ms
from .status import Status


class ClaudeRateLimitReader:
    """Read the plan usage that Claude Code caches in its .claude.json file."""

    def __init__(self, claude_home: Path) -> None:
        self.claude_home = claude_home.expanduser()
        self._stamp: tuple[Path, int, int] | None = None
        self._sample: LimitSample | None = None

    def current_status(self) -> StatusSnapshot:
        sample = self.latest_sample()
        limits = replace(sample.display(time.time()) if sample else RateLimits(), show_used=True)
        return StatusSnapshot(Status.IDLE, limits.summary(), backend="claude", rate_limits=limits)

    def latest_sample(self) -> LimitSample | None:
        path = claude_json_path(self.claude_home)
        try:
            stat = path.stat()
            stamp = (path, stat.st_mtime_ns, stat.st_size)
            if stamp != self._stamp:
                self._sample = parse_usage(json.loads(path.read_bytes()))
                self._stamp = stamp
        except (OSError, ValueError):
            pass  # Keep the last sample while Claude Code rewrites the file.
        return self._sample


def claude_json_path(home: Path) -> Path:
    # A custom CLAUDE_CONFIG_DIR holds the file itself. The default keeps it beside ~/.claude.
    inside = home / ".claude.json"
    return inside if inside.exists() else home.parent / ".claude.json"


def parse_usage(data: object) -> LimitSample | None:
    root = as_dict(data)
    cached = as_dict(root.get("cachedUsageUtilization"))
    account = as_dict(root.get("oauthAccount")).get("accountUuid")
    if account and cached.get("accountUuid") not in (None, account):
        return None  # Left over from another login.
    usage = as_dict(cached.get("utilization"))
    short = parse_window(usage.get("five_hour"), 300)
    weekly = parse_window(usage.get("seven_day"), 10080)
    if short is None and weekly is None:
        return None
    fetched = cached.get("fetchedAtMs")
    return LimitSample(fetched if type(fetched) is int else 0, short, weekly)


def parse_window(value: Any, minutes: int) -> LimitWindow | None:
    data = as_dict(value)
    used = data.get("utilization")
    if type(used) not in (int, float) or not math.isfinite(used) or used < 0:
        return None
    resets_ms = parse_time_ms(data.get("resets_at"))
    return LimitWindow(min(100.0, float(used)), minutes, resets_ms / 1000 if resets_ms else None)
