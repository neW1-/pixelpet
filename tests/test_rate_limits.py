from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from pixelpet.assistant_state import RateLimits, SessionUsage, StatusSnapshot, format_reset
from pixelpet.config import LIVE_THEMES, MarqueeConfig, RuntimeConfig
from pixelpet.daemon import PixelPetDaemon
from pixelpet.pet_pack import load_pet
from pixelpet.status import Status
from pixelpet.cli import _config_from_args, build_parser
from pixelpet.codex_rate_limits import CodexRateLimitReader
from pixelpet.rate_limit_display import render_rate_limits


def rate_event(timestamp: int, short: float, weekly: float, *, limit_id: str = "codex") -> str:
    return json.dumps({
        "type": "event_msg",
        "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": limit_id,
                "primary": {"used_percent": short, "window_minutes": 300, "resets_at": 1500},
                "secondary": {"used_percent": weekly, "window_minutes": 10080, "resets_at": 2000},
            },
        },
    })


class RateLimitsTest(unittest.TestCase):
    def test_idle_panels_scroll_both_reset_countdowns(self):
        with tempfile.TemporaryDirectory() as tmp:
            for theme in ("hal", "terminal", "reactor", "signal"):
                with self.subTest(theme=theme):
                    def render(short, weekly):
                        return render_rate_limits(RateLimits("5H", 100, 0, short, weekly), Path(tmp), theme)

                    result = render(125, 8825)
                    self.assertEqual(result.message, "H 2H05M / W 6D03:05")
                    self.assertNotEqual(result.key, render(124, 8825).key)
                    self.assertNotEqual(result.key, render(125, 8824).key)
                    self.assertEqual(render(0, None).message, "H NOW / W --")
                    with Image.open(result.path) as gif:
                        lane = (10, 0, 32, 10)
                        start = gif.convert("RGB").crop(lane).tobytes()
                        gif.seek(15)
                        self.assertNotEqual(start, gif.convert("RGB").crop(lane).tobytes())

    def test_wide_static_layout_places_quota_windows_side_by_side(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            limits = RateLimits("5H", 50, 100, 125, 8825)
            square = render_rate_limits(limits, root)
            wide = render_rate_limits(limits, root, size=(64, 16))
            self.assertNotEqual(square.key, wide.key)
            with Image.open(square.path) as source, Image.open(wide.path) as target:
                source = source.convert("RGB")
                target = target.convert("RGB")
                self.assertEqual(target.size, (64, 16))
                self.assertEqual(target.crop((0, 0, 32, 16)).tobytes(), source.crop((0, 0, 32, 16)).tobytes())
                self.assertEqual(target.crop((32, 0, 64, 16)).tobytes(), source.crop((0, 16, 32, 32)).tobytes())

    def test_daemon_uses_native_wide_live_quota_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = RuntimeConfig(
                address="test-address", theme="hal", display_mode="rate_limits",
                marquee=MarqueeConfig(cache_dir=Path(tmp)),
            )
            daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
            daemon.limit_reader = Mock(codex_home=config.codex_home)
            daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81)
            snapshot = StatusSnapshot(Status.PERMISSION_REQUIRED, "Waiting for approval")
            square = daemon.render(snapshot)
            daemon.display = Mock(size=(64, 16))
            wide = daemon.render(snapshot)

            self.assertNotEqual(square.key, wide.key)
            self.assertEqual(wide.message, "H100% W81%")
            with Image.open(wide.path) as image:
                self.assertEqual(image.size, (64, 16))
                frame = image.convert("RGB")
                self.assertIsNotNone(frame.crop((17, 0, 64, 10)).getbbox())
                self.assertIsNotNone(frame.crop((17, 11, 64, 16)).getbbox())

    def test_each_live_theme_has_its_own_wide_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshots = [StatusSnapshot(status, "test", title="A long session title") for status in Status]
            for snapshot in snapshots:
                artwork = set()
                for theme in LIVE_THEMES:
                    for limits in (RateLimits("5H", 100, 100), RateLimits("5H", 0, None, 0, 8825)):
                        with self.subTest(theme=theme, status=snapshot.status, limits=limits):
                            config = RuntimeConfig(
                                theme=theme, display_mode="rate_limits", dry_run=True, pet_id="hal",
                                marquee=MarqueeConfig(cache_dir=Path(tmp)),
                            )
                            daemon = PixelPetDaemon.from_config(config, load_pet("hal", config.assets_dir))
                            daemon.display = Mock(size=(64, 16))
                            daemon.limit_reader = Mock()
                            daemon.limit_reader.current_status.return_value.rate_limits = limits
                            rendered = daemon.render(snapshot)
                            with Image.open(rendered.path) as image:
                                self.assertEqual(image.size, (64, 16))
                                self.assertGreater(image.n_frames, 1)
                                frame = image.convert("RGB")
                                # Text stays clear of the panel edges and the artwork.
                                if theme != "hal":
                                    self.assertIsNone(frame.crop((32, 0, 33, 16)).getbbox())
                                    self.assertIsNotNone(frame.crop((33, 9, 64, 14)).getbbox())
                                    self.assertIsNotNone(frame.crop((33, 2, 64, 7)).getbbox())
                                artwork.add((theme, frame.crop((0, 0, 16, 16)).tobytes()))
                self.assertEqual(len({art for _, art in artwork}), len(LIVE_THEMES))

    def test_live_themes_follow_limits_instead_of_token_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            for theme in LIVE_THEMES:
                config = RuntimeConfig(
                    theme=theme, display_mode="rate_limits", dry_run=True, pet_id="hal",
                    marquee=MarqueeConfig(cache_dir=Path(tmp)),
                )
                daemon = PixelPetDaemon.from_config(config, load_pet("hal", config.assets_dir))
                reader = Mock(codex_home=config.codex_home)
                daemon.limit_reader = reader
                for status in Status:
                    with self.subTest(theme=theme, status=status):
                        sample = reader.current_status.return_value
                        sample.rate_limits = RateLimits("5H", 100, 100)
                        first = daemon.render(StatusSnapshot(status, "test"))
                        second = daemon.render(StatusSnapshot(status, "test", usage=SessionUsage(2000)))
                        self.assertEqual(first.key, second.key)
                        sample.rate_limits = RateLimits("5H", 0, None)
                        self.assertNotEqual(first.key, daemon.render(StatusSnapshot(status, "test")).key)
                        with Image.open(first.path) as image:
                            self.assertEqual(image.size, (32, 32))
                            self.assertGreater(image.n_frames, 1)

    def test_select_latest_account_sample_and_refresh_after_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            sessions.mkdir()
            older = sessions / "rollout-older.jsonl"
            newer = sessions / "rollout-newer.jsonl"
            older.write_text(rate_event(1000, 5, 2) + "\n")
            newer.write_text(rate_event(1100, 24, 4) + "\n" + "x" * 70000 + "\n" + rate_event(1150, 90, 90, limit_id="other"))
            os.utime(older, (1300, 1300))
            os.utime(newer, (1200, 1200))
            reader = CodexRateLimitReader(home)

            with patch("pixelpet.codex_rate_limits.time.time", return_value=1400):
                self.assertEqual(reader.current_status().rate_limits, RateLimits("5H", 76, 96, 2, 10))
                with older.open("a") as handle:
                    handle.write(rate_event(1350, 35, 10) + "\n")
                self.assertEqual(reader.current_status().rate_limits, RateLimits("5H", 65, 90, 2, 10))

            with patch("pixelpet.codex_rate_limits.time.time", return_value=1600):
                self.assertEqual(reader.current_status().rate_limits, RateLimits("5H", None, 90, 0, 7))

    def test_reset_countdown_format(self) -> None:
        self.assertEqual(format_reset(None), "--")
        self.assertEqual(format_reset(0), "NOW")
        self.assertEqual(format_reset(1), "1M")
        self.assertEqual(format_reset(125), "2H05M")
        self.assertEqual(format_reset(6 * 1440 + 185), "6D03:05")

    def test_missing_data_and_render_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(CodexRateLimitReader(root).current_status().rate_limits, RateLimits())
            first = render_rate_limits(RateLimits("5H", 50, 100), root)
            same = render_rate_limits(RateLimits("5H", 50, 100), root)
            second = render_rate_limits(RateLimits("5H", 0, 100), root)
            timed = render_rate_limits(RateLimits("5H", 50, 100, 125, 8825), root)
            next_minute = render_rate_limits(RateLimits("5H", 50, 100, 124, 8824), root)
            self.assertEqual(first.key, same.key)
            self.assertNotEqual(first.key, second.key)
            self.assertNotEqual(first.key, timed.key)
            self.assertNotEqual(timed.key, next_minute.key)
            with Image.open(first.path) as image:
                self.assertEqual(image.size, (32, 32))
                frame = image.convert("RGB")
                self.assertNotEqual(frame.getpixel((15, 13)), frame.getpixel((16, 13)))
                self.assertEqual(frame.getpixel((31, 29)), frame.getpixel((0, 29)))
            with Image.open(timed.path) as image:
                frame = image.convert("RGB")
                self.assertTrue(any(frame.getpixel((x, 7)) != (0, 0, 0) for x in range(5, 32)))
                self.assertTrue(any(frame.getpixel((x, 23)) != (0, 0, 0) for x in range(5, 32)))

    def test_select_configured_display_by_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.toml"
            config.write_text('[display]\nmode = "rate_limits"\ndevice = "2"\n[display.devices]\n"1" = "ONE"\n"2" = "TWO"\n')
            parser = build_parser()
            args = parser.parse_args(["run", "--config", str(config)])
            self.assertEqual(_config_from_args(args).address, "TWO")
            self.assertEqual(_config_from_args(args).display_mode, "rate_limits")
            args = parser.parse_args(["run", "--config", str(config), "--device", "1", "--mode", "pet"])
            self.assertEqual(_config_from_args(args).address, "ONE")
            self.assertEqual(_config_from_args(args).display_mode, "pet")


if __name__ == "__main__":
    unittest.main()
