from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .status import Status


@dataclass(frozen=True)
class SessionUsage:
    value: int
    display_kind: str = "tokens"


@dataclass(frozen=True)
class RateLimits:
    short_label: str = "HRS"
    short_remaining: int | None = None
    weekly_remaining: int | None = None
    short_reset_minutes: int | None = None
    weekly_reset_minutes: int | None = None

    def reset_message(self) -> str:
        return f"H {format_reset(self.short_reset_minutes)} / W {format_reset(self.weekly_reset_minutes)}"

    def summary(self) -> str:
        short = "--" if self.short_remaining is None else str(self.short_remaining)
        weekly = "--" if self.weekly_remaining is None else str(self.weekly_remaining)
        return (
            f"{self.short_label} {short}% LEFT (RESET {format_reset(self.short_reset_minutes)}) / "
            f"WEEK {weekly}% LEFT (RESET {format_reset(self.weekly_reset_minutes)})"
        )


def format_reset(minutes: int | None) -> str:
    if minutes is None:
        return "--"
    if minutes <= 0:
        return "NOW"
    hours, minute = divmod(minutes, 60)
    if hours >= 24:
        days, hour = divmod(hours, 24)
        return f"{days}D{hour:02}:{minute:02}"
    if hours:
        return f"{hours}H{minute:02}M"
    return f"{minute}M"


@dataclass(frozen=True)
class StatusSnapshot:
    status: Status
    reason: str
    thread_id: str | None = None
    title: str | None = None
    updated_at_ms: int | None = None
    activity: str | None = None
    cost: float | None = None
    usage: SessionUsage | None = None
    source: str = ""
    backend: str | None = None
    rate_limits: RateLimits | None = None


class StatusReader(Protocol):
    def current_status(self) -> StatusSnapshot:
        ...
