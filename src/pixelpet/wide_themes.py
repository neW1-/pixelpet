"""Native 64x16 layouts for the animated themes: artwork on the left, text on the right."""
import hashlib
import math
from pathlib import Path

from PIL import Image, ImageDraw

from .assistant_state import RateLimits, StatusSnapshot
from .detail_themes import COLORS, PANELS, panel_message
from .led_driver import WIDE_SIZE
from .live_themes import ART, live_text, quota_pair
from .marquee import RenderedGif, draw_text_unclipped, measure_text
from .status import Status

TEXT_X = 33
TEXT_WIDTH = WIDE_SIZE[0] - TEXT_X
TOP_Y = 2
BOTTOM_Y = 9
HOLD_FRAMES = 12
QUOTA_COLOR = "#bbcede"

# The first of the 16 rows to keep from each 32x32 scene, which fills rows 7 to 24.
CROP_TOPS = {"radar": 8, "bot": 8, "peaks": 8, "lighthouse": 7, "jelly": 8, "rocket": 8, "cat": 8}


def terminal(draw, phase, busy, color):
    draw.rounded_rectangle((3, 0, 28, 13), 2, fill="#071919", outline=color)
    draw.line((11, 15, 20, 15), fill=color)
    draw.line((15, 14, 16, 14), fill=color)
    if busy:
        for index, length in enumerate((17, 10, 19, 13)):
            width = min(length, max(0, phase * 5 - index * 14))
            if width:
                y = 3 + index * 2
                draw.line((6, y, 6 + width, y), fill=color if index % 2 else "#48998c")
    else:
        # The scan line also keeps GIF encoding from merging the text's hold frames.
        row = 1 + phase % 12
        draw.line((5, row, 26, row), fill="#0d2c2c")
        draw.line([(7, 4), (9, 6), (7, 8)], fill=color)
        if phase < 8:
            draw.line((12, 9, 17, 9), fill=color)


def reactor(draw, phase, busy, color):
    draw.ellipse((8, 0, 23, 15), outline="#473757")
    draw.ellipse((11, 3, 20, 12), outline="#733e7e")
    for start in (0, 120, 240):
        angle = start + phase * (22.5 if busy else 7.5)
        draw.arc((8, 0, 23, 15), angle, angle + 72, fill=color, width=2)
    radius = 1 + int(math.sin(phase * math.tau / 16) > 0)
    draw.ellipse((15 - radius, 7 - radius, 16 + radius, 8 + radius), fill=color)
    draw.rectangle((15, 7, 16, 8), fill="white")


def signal(draw, phase, busy, color):
    for index in range(10):
        x = 1 + 3 * index
        wave = math.sin((phase + index * 2) * math.tau / 16)
        height = round(4 + 3 * wave) if busy else round(1 + wave)
        draw.rectangle((x, 7 - height, x + 1, 8 + height), fill=color)
        draw.rectangle((x, 7, x + 1, 8), fill="#f3fbff")


WIDE_PANELS = {"terminal": terminal, "reactor": reactor, "signal": signal}
WIDE_THEMES = (*ART, *WIDE_PANELS)


def render_wide_theme(theme: str, snapshot: StatusSnapshot, limits: RateLimits, cache: Path) -> RenderedGif:
    status = snapshot.status
    if theme in ART:
        top, bottom, color = live_text(theme, snapshot, limits)
    else:
        color = COLORS.get(status, PANELS[theme][1])
        top, bottom = panel_message(snapshot, limits), quota_pair(limits)

    message = f"{top} / {bottom}"
    content = (theme, status.value, message, color)
    key = hashlib.sha256(f"wide-theme-v1|{content}".encode()).hexdigest()[:24]
    output = cache / f"{key}.gif"
    # Long text holds at its start, then scrolls out. Whole art cycles keep the loop seamless.
    width = measure_text(top)
    scroll = 0 if width <= TEXT_WIDTH else HOLD_FRAMES + (width + 1) // 2
    count = max(16, math.ceil(scroll / 16) * 16)
    duration = 180 if status == Status.IDLE else 100
    if not output.exists():
        cache.mkdir(parents=True, exist_ok=True)
        frames = []
        for index in range(count):
            frame = Image.new("RGB", WIDE_SIZE)
            frame.paste(paint_art(theme, index % 16, status == Status.WORKING, color), (0, 0))
            lane = Image.new("RGB", (TEXT_WIDTH, 5))
            offset = 2 * max(0, index - HOLD_FRAMES + 1) if scroll else 0
            x = -offset if scroll else (TEXT_WIDTH - width) // 2
            draw_text_unclipped(ImageDraw.Draw(lane), top, x, 0, color)
            frame.paste(lane, (TEXT_X, TOP_Y))
            x = TEXT_X + (TEXT_WIDTH - measure_text(bottom)) // 2
            draw_text_unclipped(ImageDraw.Draw(frame), bottom, x, BOTTOM_Y, QUOTA_COLOR)
            frames.append(frame)
        frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0, disposal=2)
    return RenderedGif(output, key, message, count * duration / 1000)


def paint_art(theme: str, phase: int, busy: bool, color: str) -> Image.Image:
    if theme in WIDE_PANELS:
        art = Image.new("RGB", (32, 16))
        WIDE_PANELS[theme](ImageDraw.Draw(art), phase, busy, color)
        return art
    scene = Image.new("RGB", (32, 32))
    ART[theme][0](ImageDraw.Draw(scene), phase, color)
    top = CROP_TOPS[theme]
    return scene.crop((0, top, 32, top + 16))
