"""Live stock quotes, shown one symbol at a time."""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .assistant_state import StatusSnapshot
from .codex_state import as_dict
from .config import ConfigError
from .led_driver import SQUARE_SIZE, WIDE_SIZE
from .marquee import RenderedGif, draw_text_unclipped, measure_text
from .status import Status

if TYPE_CHECKING:
    from PIL import Image

QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/spark"
STALE_SECONDS = 600
SLIDE_FONT_SIZE = 12
SLIDE_SPACE = 5
SLIDE_GAP = 16
UP, UP_DIM = (74, 220, 106), (14, 52, 24)
DOWN, DOWN_DIM = (240, 50, 40), (62, 12, 10)
WHITE, PRICE = (255, 255, 255), (120, 200, 255)
GREY, LINE = (90, 100, 112), (90, 96, 104)


@dataclass(frozen=True)
class StockQuote:
    symbol: str
    price: float | None = None
    previous_close: float | None = None
    history: tuple[float, ...] = ()
    stale: bool = False

    @property
    def ticker(self) -> str:
        return self.symbol.partition(".")[0]

    @property
    def change_percent(self) -> float | None:
        if self.price is None or not self.previous_close:
            return None
        return 100 * (self.price / self.previous_close - 1)

    def summary(self) -> str:
        if self.price is None:
            return f"{self.symbol} --"
        change = self.change_percent
        return f"{self.symbol} {format_price(self.price)}" + ("" if change is None else f" {change:+.2f}%")


class StockReader:
    """Rotate through quotes while a background thread keeps them fresh."""

    def __init__(
        self,
        symbols: tuple[str, ...],
        seconds_per_stock: float = 5.0,
        refresh_seconds: float = 30.0,
        fetch: Callable[[tuple[str, ...]], dict[str, StockQuote]] | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if not symbols:
            raise ConfigError('Stocks mode needs symbols, for example [stocks] symbols = ["AAPL"]')
        self.symbols = symbols
        self.seconds_per_stock = seconds_per_stock
        self.refresh_seconds = refresh_seconds
        self._fetch = fetch or fetch_quotes
        self._now = now
        self._started = None
        self._quotes: dict[str, StockQuote] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._failed = False
        self._thread: threading.Thread | None = None

    def current_status(self) -> StatusSnapshot:
        now = self._now()
        if self._attempted_at is None:
            self._refresh()  # The first quotes are worth waiting for.
            self._started = self._now()
        elif now - self._attempted_at >= self.refresh_seconds and not (self._thread and self._thread.is_alive()):
            self._attempted_at = now
            self._thread = threading.Thread(target=self._refresh, daemon=True)
            self._thread.start()

        quotes = self.quotes()
        page = int((self._now() - self._started) / self.seconds_per_stock) % len(quotes)
        return StatusSnapshot(
            Status.IDLE, " / ".join(quote.summary() for quote in quotes), backend="stocks", stock=quotes[page]
        )

    def quotes(self) -> tuple[StockQuote, ...]:
        """Return the last quotes in configured order, without refreshing."""
        age = None if self._fetched_at is None else self._now() - self._fetched_at
        stale = age is None or age > max(STALE_SECONDS, 3 * self.refresh_seconds)
        latest = self._quotes
        return tuple(replace(latest.get(symbol, StockQuote(symbol)), stale=stale) for symbol in self.symbols)

    def _refresh(self) -> None:
        self._attempted_at = self._now()
        try:
            quotes = self._fetch(self.symbols)
            if not quotes:
                raise ValueError("no quotes returned")
        except Exception as exc:  # Keep showing the last quotes through any outage.
            if not self._failed:
                print(f"stock quotes unavailable: {exc}", flush=True)
            self._failed = True
            return
        if self._failed:
            print("stock quotes restored", flush=True)
        self._failed = False
        self._quotes = {**self._quotes, **quotes}
        self._fetched_at = self._now()


def fetch_quotes(symbols: tuple[str, ...]) -> dict[str, StockQuote]:
    query = urlencode({"symbols": ",".join(symbols), "range": "1d", "interval": "5m"})
    request = Request(f"{QUOTE_URL}?{query}", headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=10) as response:
        return parse_quotes(json.loads(response.read(4_000_000)))


def parse_quotes(data: object) -> dict[str, StockQuote]:
    quotes = {}
    for result in as_dict(as_dict(data).get("spark")).get("result") or []:
        try:
            chart = result["response"][0]
            meta = chart["meta"]
            price = number(meta.get("regularMarketPrice"))
            if price is None:
                continue
            previous = number(meta.get("previousClose")) or number(meta.get("chartPreviousClose"))
            closes = as_dict(as_dict(chart.get("indicators")).get("quote", [{}])[0]).get("close") or []
            history = tuple(value for value in map(number, closes) if value is not None)
            quotes[result["symbol"]] = StockQuote(result["symbol"], price, previous, history)
        except (AttributeError, IndexError, KeyError, TypeError):
            continue
    return quotes


def number(value: object) -> float | None:
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def format_price(price: float) -> str:
    return f"{price:.0f}" if price >= 10_000 else f"{price:.2f}"


def draw_stock(quote: StockQuote, size: tuple[int, int]) -> Image.Image:
    from PIL import Image, ImageDraw

    wide = size == WIDE_SIZE
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    change = quote.change_percent
    color, dim = (DOWN, DOWN_DIM) if (change or 0) < 0 else (UP, UP_DIM)
    if quote.stale:
        color, dim = GREY, (24, 27, 31)
    text_color = GREY if quote.stale else WHITE

    draw_text_unclipped(draw, quote.ticker[: 7 if wide else 8], 0, 1 if wide else 0, text_color)
    price = "--" if quote.price is None else format_price(quote.price)
    draw_text_unclipped(draw, price, 0, 10 if wide else 7, text_color)
    if change is not None:
        percent = f"{abs(change):.2f}%" if abs(change) < 100 else f"{abs(change):.0f}%"
        y = 1 if wide else 14
        x = size[0] - measure_text(percent)
        draw_text_unclipped(draw, percent, x, y, color)
        base, tip = (y + 1, y + 3) if change < 0 else (y + 3, y + 1)
        draw.line((x - 6, base, x - 2, base), fill=color)
        draw.line((x - 5, y + 2, x - 3, y + 2), fill=color)
        draw.point((x - 4, tip), fill=color)
    draw_chart(draw, quote, (30, 8, 63, 15) if wide else (0, 21, 31, 31), color, dim)
    return image


def render_stock(quote: StockQuote, cache_dir: Path, size: tuple[int, int] = SQUARE_SIZE) -> RenderedGif:
    image = draw_stock(quote, size)
    content = image.tobytes()
    key = hashlib.sha256(repr((quote.symbol, size)).encode() + content).hexdigest()[:24]
    # One file per symbol, so price changes do not grow the cache.
    name = hashlib.sha256(quote.symbol.encode()).hexdigest()[:12]
    output = cache_dir.expanduser() / "stocks" / f"{name}-{size[0]}x{size[1]}.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return RenderedGif(output, key, quote.summary(), 1.0)


def draw_ticker_item(quote: StockQuote, height: int) -> Image.Image:
    """Draw one line with the name, price and change, followed by a gap."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(SLIDE_FONT_SIZE)
    change = quote.change_percent
    parts = [(quote.ticker, WHITE), ("--" if quote.price is None else format_price(quote.price), PRICE)]
    if change is not None:
        parts.append((f"{change:+.2f}%", DOWN if change < 0 else UP))
    widths = [math.ceil(font.getlength(text)) for text, _ in parts]
    image = Image.new("RGB", (sum(widths) + SLIDE_SPACE * (len(parts) - 1) + SLIDE_GAP, height))
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"  # Smoothed edges look blurry on LEDs.
    x = 0
    for (text, color), width in zip(parts, widths):
        draw.text((x, height // 2 + 4), text, font=font, fill=GREY if quote.stale else color, anchor="ls")
        x += width + SLIDE_SPACE
    return image


class StockSlider:
    """Slide every quote from right to left in one endless strip."""

    def __init__(self) -> None:
        self._content: tuple | None = None
        self._strip: Image.Image | None = None
        self._starts: list[int] = []
        self._length = 0
        self._offset = 0

    def next_frame(self, quotes: tuple[StockQuote, ...], size: tuple[int, int], step: int) -> Image.Image:
        if self._strip is None or self._content != (quotes, size):
            self._rebuild(quotes, size)
        frame = self._strip.crop((self._offset, 0, self._offset + size[0], size[1]))
        self._offset = (self._offset + step) % self._length
        return frame

    def _rebuild(self, quotes: tuple[StockQuote, ...], size: tuple[int, int]) -> None:
        from PIL import Image

        items = [draw_ticker_item(quote, size[1]) for quote in quotes]
        starts = [sum(item.width for item in items[:index]) for index in range(len(items))]
        length = sum(item.width for item in items)
        if len(starts) == len(self._starts):
            # A price can change width, so stay at the same place within the current quote.
            index = max(i for i, start in enumerate(self._starts) if start <= self._offset)
            self._offset = starts[index] + min(self._offset - self._starts[index], items[index].width - 1)
        else:
            self._offset = 0
        # Repeat the start of the strip so that the loop has no seam.
        strip = Image.new("RGB", (length + size[0], size[1]))
        x = 0
        while x < strip.width:
            for item in items:
                strip.paste(item, (x, 0))
                x += item.width
        self._strip, self._starts, self._length, self._content = strip, starts, length, (quotes, size)


def draw_chart(draw, quote: StockQuote, box: tuple[int, int, int, int], color, dim) -> None:
    left, top, right, bottom = box
    points = quote.history
    if len(points) < 2:
        return
    levels = points if quote.previous_close is None else (*points, quote.previous_close)
    low, high = min(levels), max(levels)
    span = (high - low) or 1

    def row(value: float) -> int:
        return bottom - round((value - low) / span * (bottom - top))

    columns = right - left
    rows = [row(points[round(index * (len(points) - 1) / columns)]) for index in range(columns + 1)]
    for index, y in enumerate(rows):
        if y < bottom:
            draw.line((left + index, y + 1, left + index, bottom), fill=dim)
    if quote.previous_close is not None:
        y = row(quote.previous_close)
        for x in range(left, right + 1, 4):
            draw.line((x, y, min(x + 1, right), y), fill=LINE)
    draw.line([(left + index, y) for index, y in enumerate(rows)], fill=color)
