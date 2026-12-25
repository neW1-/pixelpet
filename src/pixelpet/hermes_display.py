"""HAL-style quota and status details for Hermes role artwork."""
import hashlib
import warnings
from pathlib import Path

from PIL import Image, ImageDraw, ImageSequence

from .assistant_state import RateLimits, StatusSnapshot
from .hermes_roles import hermes_profile_name, normalize_hermes_role
from .led_driver import WIDE_SIZE
from .marquee import (
    STATUS_LABELS, RenderedGif, draw_limit_column, draw_panel_message,
    draw_status_badge, draw_text_unclipped, measure_text, normalize_message, panel_frame_count,
)
from .pet_pack import PetPackError, load_pet
from .status import Status
from .wide_display import _percent

# Bump when the artwork or layout changes so old cached frames are never reused.
RENDERER_VERSION = "hermes-pet-v4"


def hermes_sprite(role: str, status: Status, assets_dir: Path) -> Path:
    """The GIF for a role and status, falling back instead of raising.

    A partial asset deployment must not stop the daemon tick: an unknown role,
    a missing pack or a missing state degrades to the default Hermes artwork.
    """
    role = normalize_hermes_role(role)
    for pet_id in dict.fromkeys((f"hermes-{role}", "hermes-hermes")):
        try:
            pet = load_pet(pet_id, assets_dir)
        except PetPackError:
            continue
        for wanted in dict.fromkeys((status, Status.IDLE)):
            try:
                source = pet.gif_for(wanted)
            except PetPackError:
                continue
            if not source.is_file():
                continue
            if pet_id != f"hermes-{role}":
                warnings.warn(f"Hermes artwork for {role!r} unavailable; showing {pet_id}",
                              RuntimeWarning, stacklevel=2)
            return source
    raise PetPackError(f"No usable Hermes artwork for role {role!r} under {assets_dir}")


def render_hermes_pet(source: Path, role: str, snapshot: StatusSnapshot,
                      limits: RateLimits, cache: Path, size: tuple[int, int],
                      *, metric_label: str | None = None) -> RenderedGif:
    model = snapshot.model or "MODEL --"
    label = STATUS_LABELS[snapshot.status]
    agent = role if snapshot.status == Status.IDLE else hermes_profile_name(snapshot.title or role)
    details = [agent.upper(), model.upper(), label]
    if snapshot.status == Status.IDLE:
        details.append(limits.reset_message())
    elif snapshot.activity:
        # Hermes activity includes the profile name, which is already in the lane.
        activity = snapshot.activity.removeprefix((snapshot.title or "") + " ")
        details.append(activity.upper())
    if metric_label:
        details.append(metric_label)
    message = normalize_message(" / ".join(details), snapshot.status, 100)
    quota = metric_label or f"H{_percent(limits.short_shown)} W{_percent(limits.weekly_shown)}"
    content = (role, source.resolve(), source.stat().st_mtime_ns, message, quota, size)
    key = hashlib.sha256(f"{RENDERER_VERSION}|{content}".encode()).hexdigest()[:24]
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
                metric_lane = Image.new("RGB", (47, 5))
                quota_text = quota if metric_label else f"H{_percent(limits.short_shown)} W{_percent(limits.weekly_shown)}"
                metric_offset = 2 * max(0, index - 7) if metric_label else 0
                draw_text_unclipped(ImageDraw.Draw(metric_lane), quota_text, -metric_offset, 0, "#bbcede")
                image.paste(metric_lane, (17, 10))
            else:
                image = sprite.copy()
                draw = ImageDraw.Draw(image)
                draw_status_badge(draw, snapshot.status, index, "hermes")
                draw_limit_column(draw, limits)
                draw_panel_message(draw, message, index)
                if metric_label:
                    metric_lane = Image.new("RGB", (32, 5))
                    draw_text_unclipped(ImageDraw.Draw(metric_lane), metric_label,
                                        -2 * max(0, index - 7), 0, "#bbcede")
                    image.paste(metric_lane, (0, 27))
            frames.append(image)
        frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0)
    return RenderedGif(output, key, message, count * duration / 1000)
