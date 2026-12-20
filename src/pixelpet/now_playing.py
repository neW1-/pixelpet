"""Read macOS system Now Playing and render the current media."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import subprocess
import shutil
import time
import unicodedata
from pathlib import Path

from .assistant_state import StatusSnapshot
from .marquee import FONT_3X5, RenderedGif, draw_text_unclipped, measure_text
from .status import Status

# launchd does not necessarily inherit Homebrew's PATH from zsh.
def media_control_path() -> str:
    return shutil.which("media-control") or next(
        (str(path) for path in (Path("/opt/homebrew/bin/media-control"), Path("/usr/local/bin/media-control"))
         if path.is_file()),
        "media-control",
    )


def decode_artwork(value: str | None) -> bytes | None:
    from PIL import Image, ImageOps

    if not value:
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(value, validate=True))) as source:
            cover = ImageOps.fit(source.convert("RGB"), (32, 32), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            cover.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError):
        return None


APP_ICON_SCRIPT = """
ObjC.import("AppKit");
function run(argv) {
    const workspace = $.NSWorkspace.sharedWorkspace;
    const url = workspace.URLForApplicationWithBundleIdentifier(argv[0]);
    if (!url || url.isNil()) return "";
    const icon = workspace.iconForFile(url.path);
    const thumbnail = $.NSImage.alloc.initWithSize($.NSMakeSize(32, 32));
    thumbnail.lockFocus;
    icon.drawInRect($.NSMakeRect(0, 0, 32, 32));
    thumbnail.unlockFocus;
    const bitmap = $.NSBitmapImageRep.imageRepWithData(thumbnail.TIFFRepresentation);
    const png = bitmap.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $.NSDictionary.dictionary);
    return ObjC.unwrap(png.base64EncodedStringWithOptions(0));
}
"""


def read_app_icon(bundle_id: str) -> bytes | None:
    if not bundle_id:
        return None
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", APP_ICON_SCRIPT, bundle_id],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return base64.b64decode(result.stdout.strip(), validate=True) or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


YOUTUBE_TAB_SCRIPT = r"""
function run(argv) {
    const browser = Application(argv[0]);
    const safari = argv[0] === "com.apple.Safari" || argv[0] === "com.apple.SafariTechnologyPreview";
    function normalized(title) {
        return title.replace(/^\(\d+\)\s*/, "").replace(/\s*[-–—]\s*YouTube$/i, "").trim();
    }
    const mediaTitle = normalized(argv[1]);
    if (!mediaTitle || !browser.running()) return "false";
    for (const window of browser.windows()) {
        for (const tab of window.tabs()) {
            const url = tab.url();
            if (!/^https?:\/\/(([^/]+\.)?youtube\.com|youtu\.be)([/:?#]|$)/i.test(url || "")) continue;
            const title = safari ? tab.name() : tab.title();
            if (normalized(title || "") === mediaTitle) return "true";
        }
    }
    return "false";
}
"""
SCRIPTABLE_BROWSERS = {
    "com.apple.Safari", "com.apple.SafariTechnologyPreview",
    "com.google.Chrome", "com.google.Chrome.beta", "com.google.Chrome.canary",
    "com.microsoft.edgemac", "com.brave.Browser", "com.operasoftware.Opera",
    "company.thebrowser.Browser", "org.chromium.Chromium", "com.vivaldi.Vivaldi",
}


def is_youtube_media(bundle_id: str, title: str) -> bool:
    if bundle_id not in SCRIPTABLE_BROWSERS or not title:
        return False
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", YOUTUBE_TAB_SCRIPT, bundle_id, title],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return result.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def youtube_icon() -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (32, 32))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 6, 30, 25), radius=5, fill=(255, 0, 0, 255))
    draw.polygon(((13, 10), (13, 21), (22, 16)), fill=(255, 255, 255, 255))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def playback_progress(position: object, duration: object) -> float | None:
    if not isinstance(position, (int, float)) or not isinstance(duration, (int, float)):
        return None
    if not math.isfinite(position) or not math.isfinite(duration) or duration <= 0:
        return None
    return max(0.0, min(1.0, position / duration))


class NowPlayingReader:
    def __init__(self) -> None:
        self._artwork_key = None
        self._artwork = None
        self._command = media_control_path()
        self._app_icons: dict[str, bytes | None] = {}
        self._media_identity = None
        self._youtube = False
        self._youtube_checked_at = None

    def current_status(self) -> StatusSnapshot:
        try:
            result = subprocess.run(
                [self._command, "get", "--now", "--allow-missing-title"],
                capture_output=True, text=True, timeout=5, check=True,
            )
            track = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return StatusSnapshot(Status.FAILED_OFFLINE, "Now Playing unavailable", backend="now_playing")
        if not isinstance(track, dict) or not track:
            return StatusSnapshot(Status.IDLE, "No media playing", backend="now_playing")

        artwork = track.get("artworkData")
        artwork_key = hashlib.sha256(artwork.encode()).digest() if isinstance(artwork, str) else None
        if artwork_key != self._artwork_key:
            self._artwork = decode_artwork(artwork)
            self._artwork_key = artwork_key

        playing = track.get("playing") is True
        app = track.get("parentApplicationBundleIdentifier") or track.get("bundleIdentifier") or ""
        player = app.rsplit(".", 1)[-1]
        title = track.get("title") or ""
        identity = (app, title, track.get("contentItemIdentifier"))
        now = time.monotonic()
        # Browser titles can lag MediaRemote during navigation or video changes.
        # Retry failed matches so a transient mismatch cannot stick for the track.
        if identity != self._media_identity:
            self._youtube = False
            self._youtube_checked_at = None
            self._media_identity = identity
        if app in SCRIPTABLE_BROWSERS and not self._youtube and (
            self._youtube_checked_at is None or now - self._youtube_checked_at >= 3
        ):
            self._youtube = is_youtube_media(app, title)
            self._youtube_checked_at = time.monotonic()
        icon_id = "youtube" if self._youtube else app
        if icon_id not in self._app_icons:
            self._app_icons[icon_id] = youtube_icon() if self._youtube else read_app_icon(app)
        return StatusSnapshot(
            Status.WORKING if playing else Status.IDLE,
            "playing" if playing else "paused",
            title=track.get("title") or "NOW PLAYING",
            activity=track.get("artist") or ("YouTube" if self._youtube else player),
            backend="now_playing", artwork=self._artwork, app_icon=self._app_icons[icon_id],
            playback_progress=playback_progress(
                track.get("elapsedTimeNow", track.get("elapsedTime")), track.get("duration")
            ),
        )


def pixel_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.upper())
    return "".join(char if char in FONT_3X5 else " " for char in value
                   if not unicodedata.combining(char)).strip()[:120]


def render_music(snapshot: StatusSnapshot, cache_dir: Path, size: tuple[int, int]) -> RenderedGif:
    from PIL import Image, ImageDraw

    playing = snapshot.status == Status.WORKING
    title = pixel_text(snapshot.title or ("MEDIA OFFLINE" if snapshot.status == Status.FAILED_OFFLINE else "NO MEDIA"))
    artist = pixel_text(snapshot.activity or ("PAUSED" if snapshot.title else "NOW PLAYING"))
    width, height = size
    wide = height <= 16
    cover_size = 16 if wide else 18
    cover = None
    if snapshot.artwork:
        with Image.open(io.BytesIO(snapshot.artwork)) as source:
            cover = source.resize((cover_size, cover_size), Image.Resampling.LANCZOS)
    icon = None
    if snapshot.app_icon:
        icon_size = (10 if wide else 12) if cover else (14 if wide else 18)
        try:
            with Image.open(io.BytesIO(snapshot.app_icon)) as source:
                icon = source.convert("RGBA").resize((icon_size, icon_size), Image.Resampling.LANCZOS)
        except (OSError, ValueError):
            pass
    if wide:
        lane_x = (29 if icon else 18) if cover else (17 if icon else 12)
    else:
        lane_x = 0
    lane_width = width - lane_x
    progress = snapshot.playback_progress
    bar_width = lane_width
    filled = round(progress * bar_width) if progress is not None else None
    track_key = hashlib.sha256(repr(("music-v4", size, playing, title, artist, snapshot.artwork, snapshot.app_icon)).encode()).hexdigest()
    key = f"music-{track_key}-{filled}"
    path = cache_dir / "music" / f"{key}.gif"
    lines = (title, artist)
    travel = max((measure_text(line) + 10 for line in lines if measure_text(line) > lane_width), default=0)
    count = max(1, travel)
    if playing:
        count = max(16, count)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        frames = []
        for index in range(count):
            frame = Image.new("RGB", size)
            draw = ImageDraw.Draw(frame)
            pink = (255, 75, 120)
            if wide:
                origin = (1, 3)
                positions = (1, 9)
            else:
                origin = (12, 1)
                positions = (19, 25) if cover or icon else (13, 21)
            x, y = origin
            if cover:
                frame.paste(cover, (0, 0) if wide or icon else (7, 0))
                if not icon:
                    draw.point((17, 15) if wide else (29, 1), fill=pink if playing else (100, 100, 100))
            elif not icon and playing:
                for bar in range(3):
                    length = 2 + (index + bar * 3) % 7
                    draw.rectangle((x + bar * 3, y + 8 - length, x + bar * 3 + 1, y + 7), fill=pink)
            elif not icon:
                draw.rectangle((x, y + 1, x + 1, y + 7), fill=pink)
                draw.rectangle((x + 4, y + 1, x + 5, y + 7), fill=pink)
            if icon:
                if cover:
                    icon_position = (17, 2) if wide else (20, 3)
                else:
                    icon_position = (0, 1) if wide else (7, 0)
                frame.paste(icon, icon_position, icon)
                if wide:
                    draw.point((lane_x - 1, 15), fill=pink if playing else (100, 100, 100))
                else:
                    draw.point((31, 17), fill=pink if playing else (100, 100, 100))
            for line, top, color in zip(lines, positions, ((255, 255, 255), (130, 170, 205))):
                lane = Image.new("RGB", (lane_width, 5))
                lane_draw = ImageDraw.Draw(lane)
                length = measure_text(line)
                if length <= lane_width:
                    draw_text_unclipped(lane_draw, line, (lane_width - length) // 2, 0, color)
                else:
                    period = length + 10
                    offset = index % period
                    draw_text_unclipped(lane_draw, line, -offset, 0, color)
                    draw_text_unclipped(lane_draw, line, period - offset, 0, color)
                frame.paste(lane, (lane_x, top))
            if filled is not None:
                draw.line((lane_x, height - 1, width - 1, height - 1), fill=(45, 28, 38))
                if filled:
                    draw.line((lane_x, height - 1, lane_x + filled - 1, height - 1), fill=pink)
            frames.append(frame)
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
    return RenderedGif(path, key, title, count / 10)
