from __future__ import annotations

import asyncio
import math
import contextlib
import io
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from pixelpet.config import ConfigError, MarqueeConfig, RuntimeConfig, load_config
from pixelpet.daemon import PixelPetDaemon
from pixelpet.pet_pack import load_pet
from pixelpet.stocks import StockQuote, StockReader, StockSlider, draw_ticker_item, parse_quotes, render_stock

UP_QUOTE = UP = StockQuote("NVDA", 141.22, 137.77, (136.0, 138.0, 141.0))
DOWN_QUOTE = DOWN = StockQuote("MU", 806.37, 859.81, (820.0, 790.0, 806.0))


def chart(symbol: str, price: object, closes: list, previous: float = 100.0) -> dict:
    return {"symbol": symbol, "response": [{
        "meta": {"regularMarketPrice": price, "previousClose": previous},
        "indicators": {"quote": [{"close": closes}]},
    }]}


class StocksTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_parse_skips_gaps_and_bad_entries(self) -> None:
        data = {"spark": {"result": [chart("A.AS", 101.0, [99.0, None, 101]), chart("B", None, []), {"symbol": "C"}]}}
        self.assertEqual(parse_quotes(data), {"A.AS": StockQuote("A.AS", 101.0, 100.0, (99.0, 101.0))})
        self.assertEqual(parse_quotes({"spark": {"result": None}}), {})
        self.assertEqual(StockQuote("A.AS", 101.0, 100.0).summary(), "A.AS 101.00 +1.00%")

    def test_wide_quotes_use_timestamped_session_prices(self) -> None:
        entry = chart("NVDA", 100, [99, 101, None, 102])
        response = entry["response"][0]
        meta = response["meta"]
        meta.update(regularMarketTime=100, currentTradingPeriod={
            "post": {"start": 101, "end": 200}, "overnight": {"start": 200, "end": 300},
            "pre": {"start": 300, "end": 400},
        })
        data = {"spark": {"result": [entry]}}
        for timestamp, session in ((105, "POST"), (205, "OVN"), (305, "PRE")):
            response["timestamp"] = [90, 95, 99, timestamp]
            quote = parse_quotes(data, True)["NVDA"]
            self.assertEqual((quote.price, quote.session, quote.previous_close), (102, session, 100))
        meta.update(preMarketTime=306, preMarketPrice=103)
        self.assertEqual(parse_quotes(data, True)["NVDA"].price, 103)
        meta["regularMarketTime"] = 400
        self.assertEqual(parse_quotes(data, True)["NVDA"].session, "REG")
        self.assertEqual(parse_quotes(data)["NVDA"].price, 100)

    def test_age_comes_from_price_timestamp_even_after_refresh(self) -> None:
        clock = [0]
        quote = replace(UP, timestamp=1000)
        reader = StockReader(("NVDA",), fetch=lambda _: {"NVDA": quote}, now=lambda: clock[0])
        reader.extended_hours = True
        for elapsed, expected in ((0, "0M"), (3599, "59M"), (3600, "1H"), (86400, "1D"), (172800, "2D")):
            clock[0] = elapsed
            with patch("pixelpet.stocks.time.time", return_value=1000 + elapsed):
                self.assertEqual(reader.current_status().stock.age_label, expected)
                if reader._thread:
                    reader._thread.join(2)
        with patch("pixelpet.stocks.time.time", return_value=999):
            self.assertEqual(reader.quotes()[0].age_label, "--")

    def test_wide_age_colors_on_static_and_scrolling_views(self) -> None:
        for label, color in (("14M", (74, 220, 106)), ("15M", (255, 184, 82)),
                             ("59M", (255, 184, 82)), ("1H", (240, 50, 40)),
                             ("2D", (240, 50, 40)), ("--", (90, 100, 112))):
            quote = replace(UP, age_label=label, stale=True)
            with Image.open(render_stock(quote, self.root, (64, 16)).path) as page:
                self.assertIn(color, {c for _, c in page.crop((16, 6, 28, 11)).getcolors()})
            self.assertIn(color, {c for _, c in draw_ticker_item(quote, 16).getcolors()})

    def test_reader_rotates_and_survives_outages(self) -> None:
        clock = [0.0]
        fetch = Mock(return_value={"NVDA": UP, "MU": DOWN})
        reader = StockReader(("NVDA", "MU"), 5, 30, fetch, lambda: clock[0])
        self.assertEqual(reader.current_status().stock, UP)
        clock[0] = 6
        self.assertEqual(reader.current_status().stock, DOWN)
        clock[0] = 10
        self.assertEqual(reader.current_status().stock, UP)
        self.assertEqual(fetch.call_count, 1)

        fetch.side_effect = OSError("offline")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            for clock[0] in (40, 80, 700):
                reader.current_status()
                reader._thread.join(5)
            quote = reader.current_status().stock
        self.assertEqual(output.getvalue().count("unavailable"), 1)
        self.assertEqual((quote.price, quote.stale), (UP.price, True))

    def test_background_refresh_does_not_block(self) -> None:
        clock = [0.0]
        fetch = Mock(return_value={"NVDA": UP})
        reader = StockReader(("NVDA",), 5, 30, fetch, lambda: clock[0])
        reader.current_status()
        fetch.side_effect = lambda symbols: time.sleep(0.3) or {"NVDA": replace(UP, price=150.0)}
        clock[0] = 31
        started = time.monotonic()
        self.assertEqual(reader.current_status().stock.price, 141.22)
        self.assertLess(time.monotonic() - started, 0.2)
        reader._thread.join(5)
        self.assertEqual(reader.current_status().stock.price, 150.0)

    def test_render_uses_direction_color_and_fits_both_panels(self) -> None:
        quotes = (
            UP, DOWN, StockQuote("ASML.AS", 1322.6, 1299.0, (1299.0, 1322.6)), StockQuote("X"),
            StockQuote("BTC-USD", 104250.0, 50000.0, (1.0, 1.0)), replace(UP, stale=True),
        )
        for size in ((64, 16), (32, 32)):
            keys = set()
            for quote in quotes:
                rendered = render_stock(quote, self.root, size)
                keys.add(rendered.key)
                with Image.open(rendered.path) as image:
                    self.assertEqual(image.size, size)
            self.assertEqual(len(keys), len(quotes))
        self.assertEqual(render_stock(UP, self.root).key, render_stock(UP, self.root).key)
        self.assertEqual(len(list((self.root / "stocks").iterdir())), 10)

    def test_daemon_sends_only_changed_pages(self) -> None:
        config = RuntimeConfig(
            display_mode="stocks", stock_symbols=("NVDA", "MU"), dry_run=True, playback="stream",
            marquee=MarqueeConfig(cache_dir=self.root),
        )
        daemon = PixelPetDaemon.from_config(config, load_pet("hal", config.assets_dir))
        clock = [0.0]
        daemon.state_reader = StockReader(
            ("NVDA", "MU"), 5, 999, Mock(return_value={"NVDA": UP, "MU": DOWN}), lambda: clock[0]
        )
        daemon.display = Mock(size=(64, 16), show_image=AsyncMock())
        for clock[0] in (0, 1, 2, 6, 7, 11):
            asyncio.run(daemon.tick())
        self.assertEqual(daemon.display.show_image.await_count, 3)

    def test_slider_moves_evenly_and_wraps(self) -> None:
        size, quotes = (64, 16), (UP, DOWN)
        first, second = (draw_ticker_item(quote, 16) for quote in quotes)
        loop = first.width + second.width
        slider = StockSlider()
        frames = [slider.next_frame(quotes, size, 1).tobytes() for _ in range(loop + 1)]
        self.assertEqual(frames[0], first.crop((0, 0, 64, 16)).tobytes())
        self.assertEqual(frames[first.width], second.crop((0, 0, 64, 16)).tobytes())
        self.assertEqual(frames[loop], frames[0])

    def test_slider_keeps_its_place_when_a_price_changes_width(self) -> None:
        size = (64, 16)
        slider = StockSlider()
        width = draw_ticker_item(UP, 16).width
        for _ in range(width + 10):
            slider.next_frame((UP, DOWN), size, 1)
        wider = replace(UP, price=1141.22)
        self.assertGreater(draw_ticker_item(wider, 16).width, width)
        frame = slider.next_frame((wider, DOWN), size, 1)
        self.assertEqual(frame.tobytes(), draw_ticker_item(DOWN, 16).crop((10, 0, 74, 16)).tobytes())

    def test_ticker_item_fits_and_colors_by_direction(self) -> None:
        for quote, color, other in ((UP, (74, 220, 106), (240, 50, 40)), (DOWN, (240, 50, 40), (74, 220, 106))):
            colors = {color for _, color in draw_ticker_item(quote, 16).getcolors()}
            self.assertIn(color, colors)
            self.assertNotIn(other, colors)
        missing = draw_ticker_item(StockQuote("X"), 16)
        self.assertIsNotNone(missing.getbbox())
        single = StockSlider().next_frame((StockQuote("X"),), (64, 16), 2)
        self.assertIsNotNone(single.crop((40, 0, 64, 16)).getbbox())

    def test_price_follows_the_direction(self) -> None:
        from pixelpet.stocks import DOWN, PRICE, UP, draw_ticker_item, direction_color
        flat = StockQuote("X", 10.0, 10.0)
        self.assertEqual([direction_color(q) for q in (UP_QUOTE, DOWN_QUOTE, flat, StockQuote("X"))], [UP, DOWN, PRICE, PRICE])
        for quote, color, other in ((UP_QUOTE, UP, DOWN), (DOWN_QUOTE, DOWN, UP)):
            item = draw_ticker_item(replace(quote, previous_close=quote.previous_close), 16)
            font = __import__("PIL.ImageFont", fromlist=["x"]).load_default(12)
            start = math.ceil(font.getlength(quote.ticker)) + 5
            width = math.ceil(font.getlength(f"{quote.price:.2f}"))
            colors = {c for _, c in item.crop((start, 0, start + width, 16)).getcolors()}
            self.assertIn(color, colors)
            self.assertNotIn(other, colors)

    def test_daemon_slides_every_tick(self) -> None:
        config = RuntimeConfig(
            display_mode="stocks", stock_symbols=("NVDA",), stock_slide=True, dry_run=True,
            marquee=MarqueeConfig(cache_dir=self.root),
        )
        daemon = PixelPetDaemon.from_config(config, load_pet("hal", config.assets_dir))
        daemon.state_reader = StockReader(("NVDA",), 5, 999, Mock(return_value={"NVDA": UP}))
        daemon.display = Mock(size=(64, 16), show_image=AsyncMock())
        for _ in range(3):
            asyncio.run(daemon.tick())
        self.assertEqual(daemon.display.show_image.await_count, 3)
        self.assertLessEqual(daemon.sleep_seconds(), 0.1)

    def test_config(self) -> None:
        path = self.root / "config.toml"
        path.write_text('[display]\nmode = "stocks"\n[stocks]\nsymbols = ["nvda", "ASML.AS", "NVDA"]\n')
        config = load_config(path)
        self.assertEqual((config.display_mode, config.stock_symbols), ("stocks", ("NVDA", "ASML.AS")))
        for symbols in ('["A B"]', '["A&x=1"]', str([f"S{n}" for n in range(21)])):
            path.write_text(f"[stocks]\nsymbols = {symbols}\n")
            with self.assertRaises(ConfigError):
                load_config(path)
        with self.assertRaises(ConfigError):
            StockReader(())


if __name__ == "__main__":
    unittest.main()
