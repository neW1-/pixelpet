from __future__ import annotations

import hashlib
from pathlib import Path

from .assistant_state import RateLimits, StatusSnapshot, format_reset
from .detail_themes import PANELS, render_panel
from .live_themes import ART, render_live
from .led_driver import SQUARE_SIZE, WIDE_SIZE
from .status import Status
from .config import HERMES_THEMES, THEMES, default_assets_dir
from .hermes_display import hermes_sprite, render_hermes_pet
from .hermes_roles import DEFAULT_ROLE
from .marquee import (
    FONT_3X5, RenderedGif, draw_limit_column, draw_panel_message,
    draw_text_unclipped, measure_text, panel_frame_count,
)


def render_rate_limits(
    limits: RateLimits,
    cache_dir: Path,
    theme: str = "classic",
    *,
    size: tuple[int, int] = SQUARE_SIZE,
) -> RenderedGif:
    from PIL import Image, ImageDraw

    message = limits.summary()
    if theme not in THEMES:
        raise ValueError(f"Unknown rate limit theme: {theme}")
    if theme in HERMES_THEMES:
        # Idle Hermes always shows the logo girl, whatever role theme is selected.
        role = DEFAULT_ROLE
        source = hermes_sprite(role, Status.IDLE, default_assets_dir())
        return render_hermes_pet(source, role, StatusSnapshot(Status.IDLE, "Idle"), limits, cache_dir, size)
    if theme in PANELS:
        return render_panel(theme, StatusSnapshot(Status.IDLE, "Idle"), limits, cache_dir)
    if theme in ART:
        return render_live(theme, StatusSnapshot(Status.IDLE, "Idle"), limits, cache_dir)
    if theme == "hal":
        return render_hal_idle(limits, cache_dir)
    cache_id = f"rate-limits-v3|{theme}|{message}"
    if size == WIDE_SIZE:
        cache_id += "|64x16"
    key = hashlib.sha256(cache_id.encode()).hexdigest()[:24]
    output = cache_dir.expanduser() / f"{key}.gif"
    if not output.exists():
        output.parent.mkdir(parents=True, exist_ok=True)
        image = Image.new("RGB", SQUARE_SIZE)
        draw = ImageDraw.Draw(image)
        draw_limit(draw, limits.short_label, limits.short_remaining, limits.short_reset_minutes, 0, theme, limits.short_shown)
        draw_limit(draw, "WEEK", limits.weekly_remaining, limits.weekly_reset_minutes, 16, theme, limits.weekly_shown)
        if size == WIDE_SIZE:
            wide = Image.new("RGB", WIDE_SIZE)
            wide.paste(image.crop((0, 0, 32, 16)), (0, 0))
            wide.paste(image.crop((0, 16, 32, 32)), (32, 0))
            image = wide
        image.save(output, duration=1000, loop=0)
    return RenderedGif(output, key, message, 1.0)


def render_hal_idle(limits: RateLimits, cache_dir: Path) -> RenderedGif:
    from PIL import Image, ImageDraw, ImageSequence

    source = default_assets_dir() / "hal" / "gifs" / "idle.gif"
    message = limits.reset_message()
    content = (source.stat().st_mtime_ns, message, limits.short_shown, limits.weekly_shown)
    key = hashlib.sha256(f"hal-idle-v4|{content}".encode()).hexdigest()[:24]
    output = cache_dir / f"{key}.gif"
    with Image.open(source) as gif:
        duration = gif.info.get("duration", 260)
        count = panel_frame_count(message)
        total = count * duration / 1000
        if not output.exists():
            output.parent.mkdir(parents=True, exist_ok=True)
            frames = []
            eye = [frame.convert("RGB") for frame in ImageSequence.Iterator(gif)]
            for index in range(count):
                image = eye[index % len(eye)].copy()
                draw = ImageDraw.Draw(image)
                draw_limit_column(draw, limits)
                draw_panel_message(draw, message, index)
                frames.append(image)
            frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0)
    return RenderedGif(output, key, message, total)


def draw_limit(
    draw: object, label: str, remaining: int | None, reset_minutes: int | None,
    y: int, theme: str, shown: int | None,
) -> None:
    # Text and gauges use the shown value. Warning colors follow the quota left.
    reset_text = format_reset(reset_minutes)
    text = "--%" if shown is None else f"{shown}%"
    if theme in {"jumbo", "ember", "battery", "orbit"}:
        draw_compact(draw, theme, text, reset_text, remaining, y, shown)
        return
    if theme != "classic":
        accent = (255, 170, 64) if y == 0 else (66, 207, 204)
        secondary = tuple(channel // 2 for channel in accent)
        if theme == "dusk":
            accent, secondary = (218, 112, 39), (145, 66, 22)
        if remaining is not None and remaining <= 10:
            accent = (220, 48, 28)
        if theme == "minimal":
            draw_text_unclipped(draw, text, (32 - measure_text(text)) // 2, y + 2, accent)
            draw_text_unclipped(draw, reset_text, (32 - measure_text(reset_text)) // 2, y + 9, secondary)
            return

        label = "WK" if label == "WEEK" else label
        top = y + 2 if theme == "dusk" else y
        draw_text_unclipped(draw, label, 1, top, secondary)
        draw_text_unclipped(draw, text, 31 - measure_text(text), top, accent)
        draw_text_unclipped(draw, reset_text, (32 - measure_text(reset_text)) // 2, y + 10, secondary)
        if theme == "bars":
            filled = round((shown or 0) / 10)
            for index in range(10):
                x = 1 + index * 3
                lit = index < filled
                draw.rectangle((x, y + 6, x + 1, y + 8), fill=accent if lit else (25, 30, 36))
        return

    if remaining is None:
        color = (100, 110, 125)
    else:
        if remaining <= 10:
            color = (226, 35, 40)
        elif remaining <= 30:
            color = (255, 145, 35)
        else:
            color = (74, 220, 106)
    draw_text_unclipped(draw, label, 0, y, (178, 224, 255))
    draw_text_unclipped(draw, text, 32 - measure_text(text), y, color)
    reset_color = (130, 180, 220) if reset_minutes is not None else (100, 110, 125)
    draw_text_unclipped(draw, "R", 0, y + 6, reset_color)
    draw_text_unclipped(draw, reset_text, 32 - measure_text(reset_text), y + 6, reset_color)
    draw.rectangle((0, y + 12, 31, y + 14), fill=(24, 34, 43))
    if shown is not None:
        width = round(32 * shown / 100)
        if width:
            draw.rectangle((0, y + 12, width - 1, y + 14), fill=color)


def draw_compact(draw, theme, text, timer, remaining, y, shown):
    accent = (108, 213, 255) if y == 0 else (195, 139, 255)
    dim = (85, 123, 162)
    if theme == "ember":
        accent, dim = (220, 75, 25), (132, 47, 17)
    if remaining is not None and remaining <= 10:
        accent = (240, 42, 30)

    timer_x = (32 - measure_text(timer)) // 2
    if theme == "jumbo":
        # Stretch the numerals vertically and keep a small percent sign.
        digits = text[:-1]
        x = (32 - (8 * len(digits) + 3)) // 2
        for digit in digits:
            for row, pattern in enumerate(FONT_3X5[digit]):
                for col, cell in enumerate(pattern):
                    if cell == "1":
                        left = x + 2 * col
                        top = y + 2 * row
                        draw.rectangle((left, top, left + 1, min(top + 1, y + 8)), fill=accent)
            x += 8
        draw_text_unclipped(draw, "%", x, y + 2, accent)
        draw_text_unclipped(draw, timer, timer_x, y + 10, dim)
        return

    if theme == "ember":
        draw_text_unclipped(draw, text, 2, y + 1, accent)
        draw_text_unclipped(draw, timer, 30 - measure_text(timer), y + 9, dim)
        if shown is not None:
            draw.point((2 + round(27 * shown / 100), y + 7), fill=accent)
        return

    level = (shown or 0) / 100
    if theme == "battery":
        draw.rectangle((1, y + 1, 13, y + 7), outline=dim)
        draw.line((14, y + 3, 14, y + 5), fill=dim)
        width = round(9 * level)
        if width:
            draw.rectangle((3, y + 3, 2 + width, y + 5), fill=accent)
    else:
        ring = (3, y, 11, y + 8)
        draw.ellipse(ring, outline=(32, 41, 58))
        if level:
            draw.arc(ring, -90, -90 + round(360 * level), fill=accent)
        draw.point((7, y + 4), fill=accent)
    draw_text_unclipped(draw, text, 31 - measure_text(text), y + 2, accent)
    draw_text_unclipped(draw, timer, timer_x, y + 10, dim)
