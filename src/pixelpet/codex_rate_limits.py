from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .assistant_state import RateLimits, StatusSnapshot
from .codex_state import as_dict, event_time_ms
from .status import Status


@dataclass(frozen=True)
class LimitWindow:
    used_percent: float
    minutes: int
    resets_at: float | None

    def remaining(self, now: float) -> int | None:
        if self.resets_at is not None and now >= self.resets_at:
            return None
        return round(100 - self.used_percent)

    def reset_minutes(self, now: float) -> int | None:
        if self.resets_at is None:
            return None
        return max(0, math.ceil((self.resets_at - now) / 60))

    @property
    def label(self) -> str:
        if self.minutes % 1440 == 0:
            return f"{self.minutes // 1440}D"
        if self.minutes % 60 == 0:
            return f"{self.minutes // 60}H"
        return f"{self.minutes}M"


@dataclass(frozen=True)
class LimitSample:
    timestamp_ms: int
    short: LimitWindow | None
    weekly: LimitWindow | None

    def display(self, now: float) -> RateLimits:
        return RateLimits(
            short_label=self.short.label if self.short else "HRS",
            short_remaining=self.short.remaining(now) if self.short else None,
            weekly_remaining=self.weekly.remaining(now) if self.weekly else None,
            short_reset_minutes=self.short.reset_minutes(now) if self.short else None,
            weekly_reset_minutes=self.weekly.reset_minutes(now) if self.weekly else None,
        )


class CodexRateLimitReader:
    """Read the most recent account-wide Codex quota snapshot across rollouts."""

    def __init__(self, codex_home: Path) -> None:
        self.codex_home = codex_home.expanduser()
        self._cache: dict[Path, tuple[tuple[int, int], LimitSample | None]] = {}

    def current_status(self) -> StatusSnapshot:
        sample = self.latest_sample()
        limits = sample.display(time.time()) if sample else RateLimits()
        return StatusSnapshot(Status.IDLE, limits.summary(), backend="codex", rate_limits=limits)

    def latest_sample(self) -> LimitSample | None:
        latest = None
        paths = []
        for directory in ("sessions", "archived_sessions"):
            for path in (self.codex_home / directory).rglob("rollout-*.jsonl"):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                paths.append((stat.st_mtime_ns, stat.st_size, path))

        for modified_ns, size, path in sorted(paths, reverse=True):
            if latest and modified_ns // 1_000_000 < latest.timestamp_ms:
                break
            stamp = (modified_ns, size)
            cached = self._cache.get(path)
            if cached is not None and cached[0] == stamp:
                sample = cached[1]
            else:
                sample = read_latest_sample(path)
                self._cache[path] = (stamp, sample)
            if sample and (latest is None or sample.timestamp_ms > latest.timestamp_ms):
                latest = sample
        return latest


def read_latest_sample(path: Path) -> LimitSample | None:
    try:
        for line in reverse_lines(path):
            if b'"rate_limits"' not in line or b'"token_count"' not in line:
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(event, dict) and (sample := parse_sample(event)) is not None:
                return sample
    except OSError:
        pass
    return None


def reverse_lines(path: Path) -> Iterator[bytes]:
    """Read large rollouts backward in chunks, stopping at the first useful event."""
    with path.open("rb") as handle:
        position = handle.seek(0, 2)
        carry = b""
        while position:
            length = min(position, 64 * 1024)
            position -= length
            handle.seek(position)
            lines = (handle.read(length) + carry).split(b"\n")
            carry = lines.pop(0)
            yield from reversed(lines)
        if carry:
            yield carry


def parse_sample(event: dict[str, Any]) -> LimitSample | None:
    payload = as_dict(event.get("payload"))
    limits = payload.get("rate_limits")
    if event.get("type") != "event_msg" or payload.get("type") != "token_count" or not isinstance(limits, dict):
        return None
    if limits.get("limit_id") not in (None, "codex"):
        return None
    timestamp_ms = event_time_ms(event)
    if not timestamp_ms:
        return None

    primary = parse_window(limits.get("primary"))
    secondary = parse_window(limits.get("secondary"))
    windows = (primary, secondary)
    weekly = next((window for window in windows if window and window.minutes == 10080), None)
    short = next((window for window in windows if window and window.minutes < 10080), None)
    return LimitSample(timestamp_ms, short, weekly)


def parse_window(value: object) -> LimitWindow | None:
    data = as_dict(value)
    used = data.get("used_percent")
    minutes = data.get("window_minutes")
    resets_at = data.get("resets_at")
    if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
        return None
    if type(minutes) is not int or minutes <= 0:
        return None
    if type(resets_at) not in (int, float) or not math.isfinite(resets_at):
        resets_at = None
    return LimitWindow(float(used), minutes, resets_at)
