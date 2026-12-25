from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .status import Status

if TYPE_CHECKING:
    from .stocks import StockQuote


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
    show_used: bool = False  # Claude reports quota used, Codex reports quota left.

    def shown(self, remaining: int | None) -> int | None:
        return 100 - remaining if self.show_used and remaining is not None else remaining

    @property
    def short_shown(self) -> int | None:
        return self.shown(self.short_remaining)

    @property
    def weekly_shown(self) -> int | None:
        return self.shown(self.weekly_remaining)

    def reset_message(self) -> str:
        return f"H {format_reset(self.short_reset_minutes)} / W {format_reset(self.weekly_reset_minutes)}"

    def summary(self) -> str:
        short = "--" if self.short_shown is None else str(self.short_shown)
        weekly = "--" if self.weekly_shown is None else str(self.weekly_shown)
        word = "USED" if self.show_used else "LEFT"
        return (
            f"{self.short_label} {short}% {word} (RESET {format_reset(self.short_reset_minutes)}) / "
            f"WEEK {weekly}% {word} (RESET {format_reset(self.weekly_reset_minutes)})"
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
    stock: StockQuote | None = None
    artwork: bytes | None = None
    app_icon: bytes | None = None
    playback_progress: float | None = None
    model: str | None = None
    provider: str | None = None
    metric_model: str | None = None


class StatusReader(Protocol):
    def current_status(self) -> StatusSnapshot:
        ...
