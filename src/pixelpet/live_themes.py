"""Animated displays with fixed text lanes above and below the artwork."""
import hashlib
import math
from pathlib import Path

from PIL import Image, ImageDraw

from .assistant_state import RateLimits, StatusSnapshot
from .marquee import RenderedGif, draw_text_unclipped, measure_text, normalize_message
from .status import Status

ACTIVITIES = {
    "RUNNING TESTS": "TESTING", "READING FILES": "READING",
    "SEARCHING WEB": "SEARCH", "RUNNING CMD": "COMMAND",
    "RUNNING APP": "APP", "USING TOOL": "TOOL", "UPDATING GIT": "GIT EDIT",
    "CHECKING GIT": "GIT", "CHECKING GITHUB": "GITHUB",
    "CHECKING CODE": "CHECK", "INSTALLING": "INSTALL",
    "MAKING IMAGE": "IMAGE", "FETCHING WEB": "FETCH",
    "CREATING PR": "MAKE PR", "WAITING INPUT": "INPUT",
}
ALERTS = {
    Status.PERMISSION_REQUIRED: ("APPROVE", "#ff9d32"),
    Status.NEEDS_INPUT: ("INPUT", "#62baff"),
    Status.FAILED_OFFLINE: ("ERROR", "#ff4139"),
    Status.DONE: ("DONE", "#78ee80"),
}


def radar(draw, phase, color):
    draw.ellipse((7, 7, 24, 24), outline="#185048")
    draw.ellipse((11, 11, 20, 20), outline="#123b36")
    draw.line((5, 16, 26, 16), fill="#123b36")
    draw.line((16, 7, 16, 24), fill="#123b36")
    for offset, shade in enumerate((color, "#239b77", "#166552")):
        angle = math.tau * (phase - offset) / 16
        end = (round(15.5 + 8 * math.cos(angle)), round(15.5 + 8 * math.sin(angle)))
        draw.line(((16, 16), end), fill=shade)
    draw.rectangle((11, 12, 12, 13), fill=color)
    draw.point((21, 19), fill="#ffe080")


def bot(draw, phase, color):
    y = 11 + int(4 <= phase < 12)
    draw.line((16, y - 3, 16, y), fill="#779bbd")
    draw.rectangle((15, y - 4, 17, y - 3), fill=color)
    draw.rectangle((4, y + 3, 27, y + 7), fill="#466586")
    draw.rounded_rectangle((6, y, 25, y + 11), radius=3, fill="#94b7da")
    draw.rounded_rectangle((8, y + 2, 23, y + 9), radius=2, fill="#091320")
    for x in (11, 18):
        x += 1 if phase in (5, 6, 7) else 0
        draw.rectangle((x, y + (6 if phase == 13 else 4), x + 2, y + 6), fill=color)
    draw.line((14, y + 8, 17, y + 8), fill=color)


def peaks(draw, phase, color):
    y = 9 + abs(8 - phase) // 2
    draw.ellipse((17, y, 25, y + 8), fill=color)
    for row in (y + 5, y + 7):
        draw.line((17, row, 25, row), fill="black")
    draw.polygon([(0, 22), (10, 10), (20, 21), (27, 14), (31, 19), (31, 24), (0, 24)], fill="#684788")
    draw.line([(0, 22), (10, 10), (20, 21), (27, 14), (31, 19)], fill="#c68ee6")
    draw.polygon([(0, 19), (7, 22), (15, 17), (25, 23), (31, 20), (31, 24), (0, 24)], fill="#232949")
    for x, row in ((3, 9), (13, 8), (29, 11)):
        draw.point((x, row), fill="#fbe8ca")


def lighthouse(draw, phase, color):
    # The beacon sweeps behind the tower, then back across the water.
    end = round(15 + 15 * math.cos(math.tau * phase / 16))
    draw.polygon([(15, 12), (end, 9), (end, 15)], fill="#684520")
    draw.polygon([(13, 14), (17, 14), (19, 22), (11, 22)], fill="#e2d7bc")
    draw.rectangle((13, 16, 17, 18), fill="#cf4836")
    draw.rectangle((12, 13, 18, 14), fill="#506386")
    draw.rectangle((14, 11, 16, 12), fill=color)
    draw.polygon([(12, 10), (15, 7), (18, 10)], fill="#de5845")
    draw.polygon([(5, 23), (11, 20), (18, 20), (25, 23)], fill="#435275")
    draw.rectangle((0, 23, 31, 24), fill="#123359")
    for x in range(32):
        if (x + phase) % 8 < 4:
            draw.point((x, 23), fill="#4aacc2")
    draw.point((5, 8), fill="#d2ecff")
    draw.point((25, 7), fill="#d2ecff")


def jelly(draw, phase, color):
    angle = math.tau * phase / 16
    y = 9 + round(2 * math.sin(angle))
    for x in range(10, 23, 3):
        for row in range(7):
            drift = round(1.3 * math.sin(angle + row * 0.8 + x))
            draw.point((x + drift, y + 7 + row), fill="#a473ee" if x % 2 else color)
    draw.pieslice((7, y, 24, y + 15), 180, 360, fill="#7e4dab", outline=color)
    draw.line((8, y + 7, 23, y + 7), fill=color)
    draw.line((11, y + 3, 13, y + 2), fill="#ffe1fc")
    for x in (3, 27):
        row = 23 - (phase + x) % 16
        draw.ellipse((x, row, x + 2, row + 2), outline="#29577c")


def rocket(draw, phase, color):
    for x, y in ((4, 9), (9, 21), (23, 8), (28, 17), (1, 23)):
        start = (x - 2 * phase) % 32
        draw.line((start, y, start + 2, y), fill="#506284")
    y = 15 + round(2 * math.sin(math.tau * phase / 16))
    flame = 2 + phase % 4
    draw.polygon([(flame, y), (10, y - 2), (10, y + 2)], fill="#ff6126")
    draw.line((flame + 3, y, 10, y), fill="#ffe277")
    draw.polygon([(9, y - 6), (19, y), (9, y + 6)], fill="#e14a42")
    draw.rectangle((10, y - 3, 20, y + 3), fill="#c6d6ee")
    draw.polygon([(21, y - 3), (26, y), (21, y + 3)], fill="#fa6653")
    draw.ellipse((15, y - 2, 19, y + 2), fill=color, outline="#344469")
    draw.line((10, y - 2, 10, y + 2), fill="#64738e")


def cat(draw, phase, color):
    angle = math.tau * phase / 16
    firefly = (round(15 + 5 * math.sin(angle)), round(8 + 1.5 * math.cos(angle)))
    draw.point(firefly, fill=color)
    fur = "#c46e3b"
    draw.polygon([(6, 16), (6, 7), (14, 12), (17, 12), (25, 7), (25, 16)], fill=fur)
    for x, direction in ((8, 1), (23, -1)):
        draw.polygon([(x, 10), (x, 14), (x + direction * 4, 13)], fill="#fa9a91")
    draw.rounded_rectangle((6, 13, 25, 23), radius=4, fill=fur)
    for x in (13, 16, 19):
        draw.line((x, 12, x, 14), fill="#824327")
    for x in (10, 19):
        draw.rectangle((x, 16 if phase != 12 else 18, x + 2, 18), fill=color)
        if phase != 12:
            pupil = x + 1 + round(math.sin(angle))
            draw.line((pupil, 16, pupil, 18), fill="black")
    draw.ellipse((11, 19, 20, 23), fill="#ffe0ad")
    draw.line((15, 19, 16, 19), fill="#643041")
    for x, end in ((8, 2), (23, 29)):
        draw.line((x, 19, end, 18), fill="#c9aa8b")
        draw.line((x, 20, end, 22), fill="#c9aa8b")


ART = {
    "radar": (radar, "#46f7ae"),
    "bot": (bot, "#67eeff"),
    "peaks": (peaks, "#ff995e"),
    "lighthouse": (lighthouse, "#ffd071"),
    "jelly": (jelly, "#f1a4ff"),
    "rocket": (rocket, "#60e0ff"),
    "cat": (cat, "#b2ed7b"),
}


def quota(label, value):
    percent = "--" if value is None else str(value)
    return f"{label} {percent}%"


def quota_pair(limits: RateLimits) -> str:
    short = "--" if limits.short_shown is None else str(limits.short_shown)
    week = "--" if limits.weekly_shown is None else str(limits.weekly_shown)
    return f"{short}% {week}%" if len(short + week) <= 5 else f"{short} {week}%"


def live_text(theme: str, snapshot: StatusSnapshot, limits: RateLimits) -> tuple[str, str, str]:
    color = ART[theme][1]
    if snapshot.status == Status.IDLE:
        top = quota(limits.short_label, limits.short_shown)
        bottom = quota("WK", limits.weekly_shown)
    elif snapshot.backend == "hermes":
        top = normalize_message(snapshot.activity or f"{snapshot.title or 'Hermes'} {snapshot.status.value}", snapshot.status, 56)
        if snapshot.status != Status.WORKING:
            color = ALERTS[snapshot.status][1]
    elif snapshot.status == Status.WORKING:
        activity = snapshot.activity or "THINKING"
        top = normalize_message(ACTIVITIES.get(activity, activity), snapshot.status, 8)
    else:
        top, color = ALERTS[snapshot.status]

    if snapshot.status != Status.IDLE:
        bottom = quota_pair(limits)
    return top, bottom, color


def render_live(theme: str, snapshot: StatusSnapshot, limits: RateLimits, cache: Path) -> RenderedGif:
    paint = ART[theme][0]
    top, bottom, color = live_text(theme, snapshot, limits)
    message = f"{top} / {bottom}"
    key = hashlib.sha256(f"live-v3|{theme}|{message}|{color}".encode()).hexdigest()[:24]
    output = cache / f"{key}.gif"
    duration = 180 if snapshot.status == Status.IDLE else 100
    width = measure_text(top)
    scrolling = snapshot.backend == "hermes" and width > 32
    count = max(16, math.ceil((width + 8) / 2 / 16) * 16) if scrolling else 16
    if not output.exists():
        cache.mkdir(parents=True, exist_ok=True)
        frames = []
        for phase in range(count):
            image = Image.new("RGB", (32, 32))
            draw = ImageDraw.Draw(image)
            paint(draw, phase % 16, color)
            top_x = -2 * max(0, phase - 4) if scrolling else (32 - width) // 2
            draw_text_unclipped(draw, top, top_x, 0, color)
            draw_text_unclipped(draw, bottom, (32 - measure_text(bottom)) // 2, 27, "#bbcede")
            frames.append(image)
        frames[0].save(output, save_all=True, append_images=frames[1:], duration=duration, loop=0, disposal=2)
    return RenderedGif(output, key, message, count * duration / 1000)
