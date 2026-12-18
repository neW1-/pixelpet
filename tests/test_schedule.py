import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from pixelpet.cli import _config_from_args, build_parser
from pixelpet.config import ConfigError, load_config


CONFIG = """
[display]
automatic = true
device = "1"
theme = "minimal"
[display.devices]
"1" = "ONE"
"2" = "TWO"
[schedule.day]
start = "07:00"
device = "1"
brightness = 50
theme = "bars"
[schedule.night]
start = "22:00"
device = "2"
brightness = 6
theme = "dusk"
"""


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.toml"
        self.path.write_text(CONFIG)

    def test_local_boundaries(self):
        with patch("pixelpet.config.datetime") as clock:
            for hour, minute, day in [(6, 59, False), (7, 0, True), (21, 59, True), (22, 0, False)]:
                clock.now.return_value = datetime(2026, 12, 18, hour, minute)
                config = load_config(self.path)
                expected = ("ONE", 50, "bars") if day else ("TWO", 6, "dusk")
                self.assertEqual((config.address, config.brightness, config.theme), expected)

    def test_manual_overrides(self):
        args = build_parser().parse_args([
            "run", "--config", str(self.path), "--device", "2", "--theme", "classic"
        ])
        config = _config_from_args(args)
        self.assertEqual((config.address, config.theme), ("TWO", "classic"))
        self.path.write_text(CONFIG.replace("automatic = true", "automatic = false"))
        config = load_config(self.path)
        self.assertEqual((config.address, config.theme), ("ONE", "minimal"))

    def test_reject_bad_start(self):
        for start in ("28:00", "07:00", "22:60"):
            self.path.write_text(CONFIG.replace("22:00", start))
            with self.assertRaises(ConfigError):
                load_config(self.path)
