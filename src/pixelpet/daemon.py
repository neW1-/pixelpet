from __future__ import annotations

import asyncio
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from .assistant_state import RateLimits, StatusReader, StatusSnapshot
from .claude_rate_limits import ClaudeRateLimitReader
from .claude_state import ClaudeStateReader
from .hermes_state import HermesStateReader
from .hermes_display import hermes_sprite, render_hermes_pet
from .hermes_roles import DEFAULT_ROLE, configured_hermes_role, normalize_hermes_role
from .hermes_metrics import metric_for_snapshot, read_local_tokens_per_second
from .hermes_rate_limits import HermesRateLimitReader
from .codex_rate_limits import CodexRateLimitReader
from .codex_state import CodexStateReader
from .config import HERMES_THEMES, LIVE_THEMES, DEFAULT_MARQUEE_SOURCES, MarqueeConfig, RuntimeConfig
from .detail_themes import PANELS, render_panel
from .live_themes import render_live
from .led_driver import SQUARE_SIZE, WIDE_SIZE, DryRunDisplay, PixelDisplay
from .marquee import STATUS_LABELS, RenderedGif, normalize_message, render_status_gif
from .now_playing import NowPlayingReader, render_music
from .opencode_rate_limits import OpencodeGoRateLimitReader
from .opencode_state import OpencodeStateReader
from .pet_pack import PetPack, PetPackError, load_pet
from .playback import FrameSequence, gif_frame_sequence
from .rate_limit_display import render_rate_limits
from .status import Status, status_priority
from .stocks import StockReader, StockSlider, render_stock
from .vscode_state import VscodeStateReader
from .wide_display import render_wide_pet
from .wide_themes import WIDE_THEMES, render_wide_theme


def _metric_percent(value: int | None) -> str:
    return "--" if value is None else str(value)


class Display(Protocol):
    async def connect(self) -> None:
        ...

    async def disconnect(self) -> None:
        ...

    async def show_gif(self, path: Path) -> None:
        ...

    async def show_image(self, path: Path) -> None:
        ...


@dataclass
class PixelPetDaemon:
    config: RuntimeConfig
    pet: PetPack
    state_reader: StatusReader
    display: Display
    last_status: Status | None = None
    last_render_key: str | None = None
    last_sent_at: float | None = None
    now: Callable[[], float] = field(default=time.monotonic, repr=False)
    current_snapshot: StatusSnapshot | None = None
    current_rendered: RenderedGif | None = None
    last_poll_at: float | None = None
    stream_sequence: FrameSequence | None = None
    stream_render_key: str | None = None
    stream_frame_index: int = 0
    limit_reader: StatusReader | None = None
    hermes_limit_reader: StatusReader | None = None
    auto_go_limit_reader: StatusReader | None = None
    stock_slider: StockSlider = field(default_factory=StockSlider)
    slide_send_seconds: float = 0.0

    @classmethod
    def from_config(cls, config: RuntimeConfig, pet: PetPack) -> "PixelPetDaemon":
        return cls(
            config=config,
            pet=pet,
            state_reader=state_reader_for_config(config),
            display=display_for_config(config),
        )

    async def run_forever(self) -> None:
        await self.display.connect()
        try:
            while True:
                await self.tick()
                await asyncio.sleep(self.sleep_seconds())
        finally:
            await self.display.disconnect()

    async def run_once(self) -> StatusSnapshot:
        await self.display.connect()
        try:
            return await self.tick()
        finally:
            await self.display.disconnect()

    async def drop_connection(self) -> None:
        """Forget a failed link and whatever the panel was showing.

        Reconnecting must show the agent that is active *now*: the cached
        snapshot, render and stream frames from before the outage could belong
        to a different agent, so they are discarded along with the sent key.
        """
        await self.display.disconnect()
        self.last_render_key = None
        self.last_sent_at = None
        self.current_snapshot = None
        self.current_rendered = None
        self.last_poll_at = None
        self.stream_sequence = None
        self.stream_render_key = None
        self.stream_frame_index = 0

    async def reconfigure(self, config: RuntimeConfig, pet: PetPack, *, connect: bool = True) -> None:
        display_changed = display_signature(config) != display_signature(self.config)
        reader_changed = reader_signature(config) != reader_signature(self.config)
        playback_changed = config.playback != self.config.playback
        next_display = self.display
        next_reader = self.state_reader

        if reader_changed:
            next_reader = state_reader_for_config(config)

        if display_changed:
            old_display = self.display
            next_display = display_for_config(config)
            if not connect:
                await old_display.disconnect()
            elif config.address != self.config.address and isinstance(old_display, PixelDisplay):
                await next_display.connect()
                try:
                    await old_display.blank(self.config.marquee.cache_dir)
                    await old_display.disconnect()
                except Exception:
                    await next_display.disconnect()
                    raise
            else:
                await old_display.disconnect()
                try:
                    await next_display.connect()
                except Exception:
                    await old_display.connect()
                    raise

        self.config = config
        self.pet = pet
        self.state_reader = next_reader
        if reader_changed:
            self.limit_reader = None
            self.hermes_limit_reader = None
            self.auto_go_limit_reader = None
            self.current_snapshot = None
            self.last_poll_at = None
        self.display = next_display
        self.current_rendered = None
        if display_changed or playback_changed:
            self.last_render_key = None
            self.last_sent_at = None
            self.stream_sequence = None
            self.stream_render_key = None
            self.stream_frame_index = 0

    async def tick(self) -> StatusSnapshot:
        if self.config.display_mode == "stocks":
            return await self.stock_tick()
        snapshot, rendered = self.current_render()
        if self.config.playback == "stream":
            if not self.static_limits or rendered.key != self.last_render_key:
                await self.stream_frame(snapshot, rendered)
            return snapshot

        now = self.now()
        render_changed = rendered.key != self.last_render_key
        if self.should_send(rendered, now):
            await self.display.show_gif(rendered.path)
            self.last_status = snapshot.status
            self.last_render_key = rendered.key
            self.last_sent_at = self.now()
            if render_changed:
                print(status_line(snapshot, rendered.path), flush=True)
        return snapshot

    async def stock_tick(self) -> StatusSnapshot:
        self.state_reader.extended_hours = getattr(self.display, "size", SQUARE_SIZE) == WIDE_SIZE
        snapshot = self.state_reader.current_status()
        if self.config.stock_slide:
            started = self.now()
            size = getattr(self.display, "size", SQUARE_SIZE)
            frame = self.stock_slider.next_frame(self.state_reader.quotes(), size, self.config.stock_slide_step)
            path = self.config.marquee.cache_dir.expanduser() / "stocks" / "slide.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            frame.save(path)
            await self.display.show_image(path)
            self.last_render_key = None  # Any static screen that follows must be sent again.
            self.slide_send_seconds = self.now() - started
            return snapshot
        rendered = self.render(snapshot)
        if rendered.key != self.last_render_key:
            await self.display.show_image(rendered.path)
            self.last_render_key = rendered.key
            self.last_sent_at = self.now()
        return snapshot

    def current_render(self) -> tuple[StatusSnapshot, RenderedGif]:
        now = self.now()
        if self.config.playback != "stream" or self.should_poll(now):
            self.current_snapshot = self.state_reader.current_status()
            self.current_rendered = self.render(self.current_snapshot)
            self.last_poll_at = now

        if self.current_snapshot is None or self.current_rendered is None:
            self.current_snapshot = self.state_reader.current_status()
            self.current_rendered = self.render(self.current_snapshot)
            self.last_poll_at = now

        return self.current_snapshot, self.current_rendered

    def should_poll(self, now: float) -> bool:
        if self.last_poll_at is None:
            return True
        return now - self.last_poll_at >= self.config.poll_seconds

    def should_send(self, rendered: RenderedGif, now: float) -> bool:
        if rendered.key != self.last_render_key:
            return True
        if self.static_limits:
            return False
        if not self.config.replay_gifs:
            return False
        if self.last_sent_at is None:
            return True
        return now - self.last_sent_at >= rendered.duration_seconds

    async def stream_frame(self, snapshot: StatusSnapshot, rendered: RenderedGif) -> None:
        render_changed = rendered.key != self.last_render_key
        if self.stream_sequence is None or self.stream_render_key != rendered.key:
            same_music_track = (
                snapshot.backend == "now_playing"
                and self.stream_render_key is not None
                and self.stream_render_key.rsplit("-", 1)[0] == rendered.key.rsplit("-", 1)[0]
            )
            self.stream_sequence = gif_frame_sequence(rendered.path, rendered.key, self.config.marquee.cache_dir)
            self.stream_render_key = rendered.key
            if not same_music_track:
                self.stream_frame_index = 0

        frame = self.stream_sequence.frames[self.stream_frame_index % len(self.stream_sequence.frames)]
        await self.display.show_image(frame)
        self.stream_frame_index += 1
        self.last_status = snapshot.status
        self.last_render_key = rendered.key
        self.last_sent_at = self.now()
        if render_changed:
            print(status_line(snapshot, rendered.path), flush=True)

    @property
    def static_limits(self) -> bool:
        return self.config.display_mode == "rate_limits" and self.config.theme not in (*LIVE_THEMES, *HERMES_THEMES, "now_playing")

    def hermes_role(self, theme: str, snapshot: StatusSnapshot) -> str:
        """The agent whose artwork to show.

        A configured active Hermes agent always wins, whichever Hermes theme
        is selected, so switching agents cannot leave the previous agent's
        artwork on screen. A truly idle Hermes always shows the default
        Hermes logo girl, whatever role theme is selected or was active last.
        Other backends and unknown agents keep the intended fallback: the
        selected theme's own role, else the default Hermes artwork.
        """
        if snapshot.backend == "hermes":
            if snapshot.status == Status.IDLE:
                return DEFAULT_ROLE
            return normalize_hermes_role(snapshot.title)
        return configured_hermes_role(theme) or normalize_hermes_role(theme)

    def sleep_seconds(self) -> float:
        if self.config.display_mode == "stocks":
            # Bluetooth takes most of each 100 ms slide frame.
            return max(0.01, 0.1 - self.slide_send_seconds) if self.config.stock_slide else 1.0
        if self.config.playback == "stream" and not self.static_limits:
            return max(0.05, self.config.stream_frame_ms / 1000)
        return self.config.poll_seconds

    def render(self, snapshot: StatusSnapshot) -> RenderedGif:
        size = getattr(self.display, "size", SQUARE_SIZE)
        if self.config.display_mode == "rate_limits" and self.config.theme == "now_playing":
            return render_music(snapshot, self.config.marquee.cache_dir, size)
        if snapshot.stock is not None:
            return render_stock(snapshot.stock, self.config.marquee.cache_dir, size)
        limits = None
        if self.static_limits:
            return render_rate_limits(
                snapshot.rate_limits or RateLimits(), self.config.marquee.cache_dir, self.config.theme, size=size
            )
        if self.config.display_mode == "rate_limits":
            if self.limit_reader is None:
                self.limit_reader = limit_reader_for_config(self.config)
            reader = self.limit_reader
            if snapshot.backend == "hermes" and self.config.limits_backend not in ("hermes_agent", "opencode_cli") and self.config.theme not in HERMES_THEMES:
                if self.hermes_limit_reader is None:
                    self.hermes_limit_reader = HermesRateLimitReader(self.config.hermes_home)
                reader = self.hermes_limit_reader
            auto_hermes_active = (self.config.theme in HERMES_THEMES
                                  and self.config.limits_backend == "auto"
                                  and snapshot.status != Status.IDLE)
            limits = RateLimits() if auto_hermes_active else (reader.current_status().rate_limits or RateLimits())
            metric_label = None
            if self.config.theme in HERMES_THEMES and self.config.limits_backend == "auto":
                if snapshot.status == Status.IDLE:
                    # Idle retains the configured cloud countdown by default.
                    pass
                else:
                    metric = metric_for_snapshot(snapshot)
                    if metric == "codex":
                        if self.hermes_limit_reader is None:
                            self.hermes_limit_reader = HermesRateLimitReader(self.config.hermes_home)
                        limits = self.hermes_limit_reader.current_status().rate_limits or RateLimits()
                        metric_label = f"CODEX H{_metric_percent(limits.short_remaining)} W{_metric_percent(limits.weekly_remaining)} LEFT"
                    elif metric == "go":
                        if self.auto_go_limit_reader is None:
                            self.auto_go_limit_reader = OpencodeGoRateLimitReader()
                        limits = self.auto_go_limit_reader.current_status().rate_limits or RateLimits()
                        metric_label = f"GO H{_metric_percent(limits.short_shown)} W{_metric_percent(limits.weekly_shown)} USED"
                    elif metric == "local":
                        sample = read_local_tokens_per_second()
                        metric_label = "LOCAL LAST -- TOK/S" if sample is None else f"LOCAL LAST {sample[0]:g} TOK/S"
                        if sample is not None and sample[1] != "age unknown":
                            metric_label += f" {sample[1].upper()}"
                        limits = RateLimits()
                    else:
                        limits = RateLimits()
                        metric_label = "PROVIDER UNKNOWN"
            if self.config.theme in HERMES_THEMES:
                role = self.hermes_role(self.config.theme, snapshot)
                try:
                    source = hermes_sprite(role, snapshot.status, self.config.assets_dir)
                except PetPackError:
                    # Last resort so a broken asset deployment cannot stop the tick.
                    warnings.warn("No Hermes role artwork available; showing the configured pet",
                                  RuntimeWarning, stacklevel=2)
                    source = self.pet.gif_for(snapshot.status)
                return render_hermes_pet(source, role, snapshot, limits,
                                         self.config.marquee.cache_dir, size, metric_label=metric_label)
            if size == WIDE_SIZE:
                if self.config.theme in WIDE_THEMES:
                    return render_wide_theme(self.config.theme, snapshot, limits, self.config.marquee.cache_dir)
            else:
                if self.config.theme in PANELS:
                    return render_panel(self.config.theme, snapshot, limits, self.config.marquee.cache_dir)
                if snapshot.status == Status.IDLE:
                    return render_rate_limits(limits, self.config.marquee.cache_dir, self.config.theme)
                if self.config.theme != "hal":
                    return render_live(self.config.theme, snapshot, limits, self.config.marquee.cache_dir)
        marquee_config = effective_marquee_config(self.config.marquee)
        message = marquee_message(
            snapshot,
            self.config.marquee.source,
            self.config.marquee.sources,
            self.config.marquee.per_source_max_chars or self.config.marquee.max_chars,
            self.config.marquee.separator,
        )
        source = self.pet.gif_for(snapshot.status)
        if size == WIDE_SIZE:
            return render_wide_pet(source, snapshot, message, marquee_config, limits)
        return render_status_gif(
            source,
            self.pet.pet_id,
            snapshot.status,
            message,
            marquee_config,
            cost=None if limits else snapshot.cost,
            backend=snapshot.backend,
            usage=None if limits else snapshot.usage,
            limits=limits,
        )


def status_line(snapshot: StatusSnapshot, gif_path: Path) -> str:
    if snapshot.rate_limits is not None:
        return f"rate_limits={snapshot.rate_limits.summary()} gif={gif_path}"
    activity = f" activity={snapshot.activity}" if snapshot.activity else ""
    thread = f" thread={snapshot.thread_id[:8]}" if snapshot.thread_id else ""
    return f"status={snapshot.status.value}{activity}{thread} gif={gif_path}"


class CompositeStatusReader:
    def __init__(self, readers: list[tuple[str, StatusReader]]) -> None:
        self._readers = readers

    def current_status(self) -> StatusSnapshot:
        snapshots: list[StatusSnapshot] = []
        for source, reader in self._readers:
            try:
                snap = reader.current_status()
                snapshots.append(replace(snap, source=source))
            except Exception:
                continue
        if not snapshots:
            return StatusSnapshot(status=Status.IDLE, reason="all readers failed")
        return max(snapshots, key=multi_status_sort_key)


def build_state_reader(backend: str, config: RuntimeConfig) -> StatusReader:
    if backend == "codex_desktop":
        return CodexStateReader(
            codex_home=config.codex_home,
            done_timeout_seconds=config.done_timeout_seconds,
            active_window_seconds=config.active_window_seconds,
        )
    if backend == "opencode_cli":
        return OpencodeStateReader(
            db_path=config.opencode_db_path,
            done_timeout_seconds=config.done_timeout_seconds,
            active_window_seconds=config.active_window_seconds,
        )
    if backend == "vscode_copilot":
        return VscodeStateReader(
            user_dir=config.vscode_user_dir,
            done_timeout_seconds=config.done_timeout_seconds,
            active_window_seconds=config.active_window_seconds,
        )
    if backend == "hermes_agent":
        return HermesStateReader(config.hermes_home, config.done_timeout_seconds)
    if backend == "claude_code":
        return ClaudeStateReader(config.claude_home, done_timeout_seconds=config.done_timeout_seconds)
    raise ValueError(f"Unknown assistant backend: {backend!r}")


def limit_reader_for_config(config: RuntimeConfig) -> StatusReader:
    if config.limits_backend == "opencode_cli":
        return OpencodeGoRateLimitReader()
    if config.theme in HERMES_THEMES or config.limits_backend == "hermes_agent":
        return HermesRateLimitReader(config.hermes_home)
    if config.limits_backend == "claude_code":
        return ClaudeRateLimitReader(config.claude_home)
    return CodexRateLimitReader(config.codex_home)


def state_reader_for_config(config: RuntimeConfig) -> StatusReader:
    if config.display_mode == "stocks":
        return StockReader(config.stock_symbols, config.stock_seconds, config.stock_refresh_seconds)
    if config.display_mode == "rate_limits" and config.theme == "now_playing":
        return NowPlayingReader()
    if config.display_mode == "rate_limits" and config.theme in HERMES_THEMES:
        return HermesStateReader(config.hermes_home, min(config.done_timeout_seconds, 5))
    if config.display_mode == "rate_limits" and config.theme in LIVE_THEMES:
        backend = "hermes_agent" if config.limits_backend == "auto" else config.limits_backend
        reader = build_state_reader(backend, config)
        if backend != "hermes_agent" and "hermes_agent" in config.assistant_backends:
            return CompositeStatusReader([(config.limits_backend, reader), ("hermes_agent", build_state_reader("hermes_agent", config))])
        return reader
    if config.display_mode == "rate_limits":
        if config.limits_backend != "hermes_agent" and "hermes_agent" in config.assistant_backends:
            return RecentLimitReader(config)
        return limit_reader_for_config(config)
    readers: list[tuple[str, StatusReader]] = [
        (backend, build_state_reader(backend, config))
        for backend in config.assistant_backends
    ]
    if len(readers) == 1:
        return readers[0][1]
    return CompositeStatusReader(readers)


class RecentLimitReader:
    def __init__(self, config: RuntimeConfig) -> None:
        backend = "hermes_agent" if config.limits_backend == "auto" else config.limits_backend
        self.state = CompositeStatusReader([
            (backend, build_state_reader(backend, config)),
            ("hermes_agent", build_state_reader("hermes_agent", config)),
        ])
        self.regular = limit_reader_for_config(config)
        self.hermes = HermesRateLimitReader(config.hermes_home)
        # An explicitly chosen limits provider wins over the Hermes-quota
        # convenience swap; only the legacy providers keep it.
        self.hermes_quota_override = config.limits_backend not in ("hermes_agent", "opencode_cli")

    def current_status(self) -> StatusSnapshot:
        snapshot = self.state.current_status()
        if snapshot.source == "hermes_agent" and self.hermes_quota_override:
            return self.hermes.current_status()
        return self.regular.current_status()


def multi_status_sort_key(snapshot: StatusSnapshot) -> tuple[int, int, int]:
    urgent = snapshot.status in {Status.PERMISSION_REQUIRED, Status.NEEDS_INPUT}
    active = snapshot.status == Status.WORKING
    return (2 if urgent else 1 if active else 0, snapshot.updated_at_ms or 0, status_priority(snapshot.status))


def display_for_config(config: RuntimeConfig) -> Display:
    if config.dry_run:
        return DryRunDisplay()
    if not config.address:
        raise ValueError("Display address is required unless --dry-run is set.")
    return PixelDisplay(config.address, brightness=config.brightness, save_slot=config.save_slot)


def display_signature(config: RuntimeConfig) -> tuple[bool, str | None, int | None, int | None]:
    return (config.dry_run, config.address, config.brightness, config.save_slot)


def reader_signature(config: RuntimeConfig) -> tuple:
    return (
        config.theme in LIVE_THEMES,
        config.theme in HERMES_THEMES,
        config.theme == "now_playing",
        config.display_mode,
        config.stock_symbols,
        config.stock_seconds,
        config.stock_refresh_seconds,
        config.assistant_backends,
        config.limits_backend,
        config.codex_home,
        config.claude_home,
        config.hermes_home,
        config.opencode_db_path,
        config.vscode_user_dir,
        config.done_timeout_seconds,
        config.active_window_seconds,
    )


def effective_marquee_config(config: MarqueeConfig) -> MarqueeConfig:
    if config.source.strip().lower() != "rotate":
        return config

    source_count = len([source for source in config.sources if source.strip().lower() != "rotate"])
    source_count = max(1, source_count)
    source_limit = max(1, config.per_source_max_chars or config.max_chars)
    rotate_max_chars = source_limit * source_count + len(config.separator) * (source_count - 1)
    return replace(config, max_chars=max(config.max_chars, rotate_max_chars))


def marquee_message(
    snapshot: StatusSnapshot,
    source: str,
    sources: tuple[str, ...] | None = None,
    max_chars: int | None = None,
    separator: str = " / ",
) -> str | None:
    normalized = source.strip().lower()
    if normalized == "rotate":
        return rotated_marquee_message(snapshot, sources or DEFAULT_MARQUEE_SOURCES, max_chars, separator)
    if normalized in {"thread_title", "title"}:
        return snapshot.title
    if normalized == "reason":
        return snapshot.reason
    if normalized == "activity":
        return snapshot.activity
    if normalized in {"status", "status_label"}:
        return STATUS_LABELS[snapshot.status]
    if normalized == "thread_id":
        return snapshot.thread_id[:8] if snapshot.thread_id else None
    return STATUS_LABELS[snapshot.status]


def rotated_marquee_message(
    snapshot: StatusSnapshot,
    sources: tuple[str, ...],
    max_chars: int | None,
    separator: str,
) -> str:
    messages: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if source.strip().lower() == "rotate":
            continue
        message = marquee_message(snapshot, source)
        if not message:
            continue
        if max_chars is not None:
            message = normalize_message(message, snapshot.status, max_chars)
        key = " ".join(message.split()).lower()
        if not key or key in seen:
            continue
        messages.append(message)
        seen.add(key)
    return separator.join(messages) or STATUS_LABELS[snapshot.status]
