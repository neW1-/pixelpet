from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from .assistant_state import RateLimits, StatusSnapshot
from .config import MarqueeConfig
from .led_driver import WIDE_SIZE
from .marquee import (
    STATUS_LABELS,
    RenderedGif,
    draw_status_badge,
    draw_text_unclipped,
    gif_duration_seconds,
    measure_text,
    normalize_message,
    scroll_positions,
    token_lines,
)

DETAIL_X = 17
DETAIL_WIDTH = WIDE_SIZE[0] - DETAIL_X


def render_wide_pet(
    source: Path,
    snapshot: StatusSnapshot,
    message: str | None,
    config: MarqueeConfig,
    limits: RateLimits | None = None,
) -> RenderedGif:
    from PIL import Image, ImageDraw, ImageSequence

    label = STATUS_LABELS[snapshot.status]
    detail = normalize_message(message, snapshot.status, config.max_chars) if config.enabled else ""
    if detail == label:
        detail = ""
    if limits is not None:
        detail = f"H{_percent(limits.short_remaining)} W{_percent(limits.weekly_remaining)}"
    elif config.show_cost:
        usage = ""
        if snapshot.usage is not None and snapshot.usage.display_kind == "tokens":
            value, suffix = token_lines(snapshot.usage.value)
            usage = f"{value}{suffix.strip()} TOK"
        elif snapshot.cost is not None:
            usage = f"USD {snapshot.cost:.2f}"
        detail = " / ".join(part for part in (detail, usage) if part)

    stat = source.stat()
    payload = (
        "wide-pet-v1", source.resolve(), stat.st_mtime_ns, stat.st_size,
        snapshot.status.value, snapshot.backend, detail,
        config.badge_patterns, config.frame_ms, config.scroll_step_px, config.max_frames,
    )
    key = hashlib.sha256(repr(payload).encode()).hexdigest()[:24]
    output = config.cache_dir.expanduser() / f"{key}.gif"
    if not output.exists():
        with Image.open(source) as gif:
            sprites = [
                (frame.convert("RGB").resize((16, 16), Image.Resampling.NEAREST),
                 int(frame.info.get("duration") or 100))
                for frame in ImageSequence.Iterator(gif)
            ]

        scrolling = measure_text(detail) > DETAIL_WIDTH
        offsets = (
            scroll_positions(detail, config.scroll_step_px, config.max_frames, lane_width=DETAIL_WIDTH)
            if scrolling else (0,) * len(sprites)
        )
        frames = []
        durations = []
        for index, offset in enumerate(offsets):
            sprite, sprite_ms = sprites[index % len(sprites)]
            frame = Image.new("RGB", WIDE_SIZE)
            frame.paste(sprite, (0, 0))
            draw = ImageDraw.Draw(frame)
            label_x = DETAIL_X
            if config.badge_patterns:
                badge = Image.new("RGB", (10, 10))
                draw_status_badge(ImageDraw.Draw(badge), snapshot.status, index, snapshot.backend)
                frame.paste(badge, (DETAIL_X, 0))
                label_x += 12
            draw_text_unclipped(draw, label, label_x, 2)
            if detail:
                lane = Image.new("RGB", (DETAIL_WIDTH, 5))
                draw_text_unclipped(ImageDraw.Draw(lane), detail, offset, 0)
                frame.paste(lane, (DETAIL_X, 11))
            frames.append(frame)
            durations.append(max(20, config.frame_ms) if scrolling else sprite_ms)

        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".gif", delete=False) as handle:
            temporary = Path(handle.name)
        try:
            frames[0].save(
                temporary, save_all=True, append_images=frames[1:], duration=durations, loop=0, disposal=2
            )
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
    return RenderedGif(output, key, detail or label, gif_duration_seconds(output))


def _percent(value: int | None) -> str:
    return "--%" if value is None else f"{value}%"
