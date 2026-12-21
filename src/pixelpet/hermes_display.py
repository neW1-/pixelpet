"""HAL-style quota and status details for Hermes role artwork."""
import hashlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageSequence

from .assistant_state import RateLimits, StatusSnapshot
from .led_driver import WIDE_SIZE
from .marquee import (
    STATUS_LABELS, RenderedGif, draw_limit_column, draw_panel_message,
    draw_status_badge, draw_text_unclipped, measure_text, normalize_message, panel_frame_count,
)
from .status import Status
from .wide_display import _percent


def render_hermes_pet(source: Path, role: str, snapshot: StatusSnapshot,
                      limits: RateLimits, cache: Path, size: tuple[int, int]) -> RenderedGif:
    model = snapshot.model or "MODEL --"
    label = STATUS_LABELS[snapshot.status]
    agent = role if snapshot.status == Status.IDLE else snapshot.title or role
    details = [agent.upper(), model.upper(), label]
    if snapshot.status == Status.IDLE:
        details.append(limits.reset_message())
    elif snapshot.activity:
        # Hermes activity includes the profile name, which is already in the lane.
        activity = snapshot.activity.removeprefix((snapshot.title or "") + " ")
        details.append(activity.upper())
    message = normalize_message(" / ".join(details), snapshot.status, 100)
    quota = f"H{_percent(limits.short_shown)} W{_percent(limits.weekly_shown)}"
    content = (source.resolve(), source.stat().st_mtime_ns, message, quota, size)
    key = hashlib.sha256(f"hermes-pet-v1|{content}".encode()).hexdigest()[:24]
    output = cache / f"{key}.gif"
    duration = 160
    count = panel_frame_count(message)
    if not output.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as gif:
            sprites = [frame.convert("RGB") for frame in ImageSequence.Iterator(gif)]
        frames = []
        for index in range(count):
            sprite = sprites[index % len(sprites)]
            if size == WIDE_SIZE:
                image = Image.new("RGB", WIDE_SIZE)
                image.paste(sprite.crop((10, 10, 32, 32)).resize((16, 16), Image.Resampling.NEAREST), (0, 0))
                draw = ImageDraw.Draw(image)
                lane = Image.new("RGB", (47, 5))
                offset = 2 * max(0, index - 7)
                draw_text_unclipped(ImageDraw.Draw(lane), message, -offset, 0, "#e8f4ff")
                image.paste(lane, (17, 1))
                draw_text_unclipped(draw, quota, 17 + max(0, (47 - measure_text(quota)) // 2), 10, "#bbcede")
            else:
                image = sprite.copy()
                draw = ImageDraw.Draw(image)
                draw_status_badge(draw, snapshot.status, index, "hermes")
                draw_limit_column(draw, limits)
                draw_panel_message(draw, message, index)
            frames.append(image)
        frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0)
    return RenderedGif(output, key, message, count * duration / 1000)
