"""Status-aware art for the 32-pixel display."""
import hashlib
import math
from pathlib import Path

from PIL import Image, ImageDraw

from .assistant_state import RateLimits, StatusSnapshot
from .marquee import (
    STATUS_LABELS, RenderedGif, draw_limit_column, draw_status_badge,
    draw_panel_message, draw_text_unclipped, measure_text, normalize_message, panel_frame_count,
)
from .status import Status

COLORS = {
    Status.PERMISSION_REQUIRED: "#ff9634",
    Status.NEEDS_INPUT: "#62baff",
    Status.FAILED_OFFLINE: "#ff4236",
    Status.DONE: "#75ee83",
}
SYMBOLS = {
    Status.PERMISSION_REQUIRED: "?",
    Status.NEEDS_INPUT: "!",
    Status.FAILED_OFFLINE: "X",
    Status.DONE: "OK",
}


def terminal(draw, phase, busy, color):
    draw.rounded_rectangle((8, 11, 30, 27), 2, fill="#071919", outline=color)
    draw.line((10, 14, 28, 14), fill="#26615d")
    draw.line((16, 29, 22, 29), fill=color)
    draw.line((19, 27, 19, 29), fill=color)
    if busy:
        for index, length in enumerate((13, 8, 15, 10)):
            width = min(length, max(0, phase * 4 - index * 12))
            if width:
                y = 16 + index * 2
                draw.line((11, y, 11 + width, y), fill=color if index % 2 else "#48998c")
    else:
        draw.line([(11, 18), (13, 20), (11, 22)], fill=color)
        if phase < 8:
            draw.line((16, 22, 20, 22), fill=color)


def reactor(draw, phase, busy, color):
    draw.ellipse((10, 11, 28, 29), outline="#473757")
    draw.ellipse((13, 14, 25, 26), outline="#733e7e")
    for start in (0, 120, 240):
        angle = start + phase * (22.5 if busy else 7.5)
        draw.arc((10, 11, 28, 29), angle, angle + 72, fill=color, width=2)
    radius = 2 + round(math.sin(phase * math.tau / 16))
    draw.ellipse((19-radius, 20-radius, 19+radius, 20+radius), fill=color)
    draw.point((19, 20), fill="white")


def signal(draw, phase, busy, color):
    for index in range(8):
        x = 8 + 3 * index
        wave = math.sin((phase + index * 2) * math.tau / 16)
        height = round(5 + 4 * wave) if busy else round(1 + wave)
        draw.rectangle((x, 20-height, x+1, 20+height), fill=color)
        draw.line((x, 20, x+1, 20), fill="#f3fbff")


PANELS = {
    "terminal": (terminal, "#45efaf"),
    "reactor": (reactor, "#ed99ff"),
    "signal": (signal, "#55cfff"),
}


def panel_message(snapshot: StatusSnapshot, limits: RateLimits) -> str:
    status = snapshot.status
    if status == Status.IDLE:
        return limits.reset_message()
    details = [STATUS_LABELS[status]]
    if status == Status.WORKING and snapshot.activity:
        details.append(snapshot.activity)
    if snapshot.title:
        details.append(snapshot.title[:18])
    return normalize_message(" / ".join(details), status, 56)


def render_panel(theme: str, snapshot: StatusSnapshot, limits: RateLimits, cache: Path) -> RenderedGif:
    paint, accent = PANELS[theme]
    status = snapshot.status
    busy = status == Status.WORKING
    color = COLORS.get(status, accent)
    message = panel_message(snapshot, limits)
    backend = snapshot.backend or "codex"
    content = (theme, status.value, backend, message, limits.short_shown, limits.weekly_shown)
    key = hashlib.sha256(f"panel-v2|{content}".encode()).hexdigest()[:24]
    output = cache / f"{key}.gif"
    count = panel_frame_count(message)
    duration = 180 if status == Status.IDLE else 100
    if not output.exists():
        cache.mkdir(parents=True, exist_ok=True)
        frames = []
        for index in range(count):
            frame = Image.new("RGB", (32, 32))
            draw = ImageDraw.Draw(frame)
            draw_status_badge(draw, status, index, backend)
            draw_limit_column(draw, limits)
            draw_panel_message(draw, message, index)
            phase = index % 16
            paint(draw, phase, busy, color)
            if status in SYMBOLS:
                symbol = SYMBOLS[status]
                draw.rectangle((15, 16, 23, 24), fill="black")
                draw_text_unclipped(draw, symbol, 19 - measure_text(symbol) // 2, 18, color)
            frames.append(frame)
        frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0, disposal=2)
    return RenderedGif(output, key, message, count * duration / 1000)
