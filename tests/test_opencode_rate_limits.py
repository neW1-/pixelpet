from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from pixelpet.assistant_state import RateLimits, StatusSnapshot
from pixelpet.cli import _config_from_args, build_parser
from pixelpet.claude_rate_limits import ClaudeRateLimitReader
from pixelpet.codex_rate_limits import CodexRateLimitReader, LimitWindow
from pixelpet.config import ConfigError, MarqueeConfig, RuntimeConfig, load_config
from pixelpet.daemon import PixelPetDaemon, RecentLimitReader, limit_reader_for_config
from pixelpet.hermes_rate_limits import HermesRateLimitReader
from pixelpet.led_driver import SQUARE_SIZE
from pixelpet.opencode_rate_limits import GO_USAGE_URL, OpencodeGoRateLimitReader, parse_usage, parse_window
from pixelpet.pet_pack import load_pet
from pixelpet.status import Status

UNAVAILABLE = "HRS --% USED (RESET --) / WEEK --% USED (RESET --)"

# Account API shape (https://opencode.ai/zen/go/v1/usage). The monthly meter has
# no slot in the shared display model and must never reach the panel.
GO_ACCOUNT_PAYLOAD = {
    "usage": {
        "rolling": {"percent": 4.0, "resetsAt": 1500},
        "weekly": {"percent": 1.0, "resetsAt": 2000},
        "monthly": {"percent": 55.0, "resetsAt": 3000},
    }
}

# Local server shape (`opencode api GET /api/experimental/usage/limits`).
GO_LOCAL_PAYLOAD = {"data": {"go": {"rolling": {"percent": 8}, "weekly": {"percent": 2}}}}
GO_LOCAL_ISO_RESET = {"data": {"go": {"rolling": {"percent": 8}, "weekly": {"percent": 2, "resetsAt": "1970-01-01T00:33:20Z"}}}}


def codex_rate_event(timestamp: int, short: float, weekly: float) -> str:
    return json.dumps({
        "type": "event_msg",
        "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": short, "window_minutes": 300, "resets_at": 1500},
                "secondary": {"used_percent": weekly, "window_minutes": 10080, "resets_at": 2000},
            },
        },
    })


def write_codex_rollout(home: Path) -> None:
    """Seed a codex home that renders 76% / 96% LEFT at the frozen test time."""
    sessions = home / "sessions"
    sessions.mkdir(parents=True)
    path = sessions / "rollout-pixelpet.jsonl"
    path.write_text(codex_rate_event(1000, 24, 4) + "\n")
    os.utime(path, (1400, 1400))


class OpencodeGoParseTest(unittest.TestCase):
    def test_account_payload_maps_rolling_and_weekly_meters(self) -> None:
        sample = parse_usage(GO_ACCOUNT_PAYLOAD)
        assert sample is not None
        self.assertEqual(sample.short, LimitWindow(4.0, 300, 1500.0))
        self.assertEqual(sample.weekly, LimitWindow(1.0, 10080, 2000.0))

    def test_local_payload_maps_the_same_meters_and_iso_resets(self) -> None:
        sample = parse_usage(GO_LOCAL_ISO_RESET)
        assert sample is not None
        self.assertEqual(sample.short, LimitWindow(8.0, 300, None))
        self.assertEqual(sample.weekly, LimitWindow(2.0, 10080, 2000.0))

    def test_empty_or_monthly_only_payloads_are_unavailable(self) -> None:
        payloads = (
            {},
            None,
            [],
            "usage",
            {"usage": {}},
            {"usage": "nope"},
            {"data": {}},
            {"data": {"go": {}}},
            {"data": {"go": {"monthly": {"percent": 55}}}},
            {"usage": {"monthly": {"percent": 55, "resetsAt": 3000}}},
            {"usage": {"rolling": {"percent": "4"}, "weekly": {"percent": 101}}},
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertIsNone(parse_usage(payload))

    def test_partial_payload_keeps_the_healthy_meter(self) -> None:
        sample = parse_usage({"usage": {"rolling": {"percent": 4}, "weekly": {"percent": 140}}})
        assert sample is not None
        self.assertEqual(sample.short, LimitWindow(4.0, 300, None))
        self.assertIsNone(sample.weekly)

    def test_parse_window_validates_the_used_percent(self) -> None:
        for bad in (
            None,
            True,
            "4",
            4,
            [4],
            {"percent": "4"},
            {"percent": True},
            {"percent": -1},
            {"percent": 101},
            {"percent": float("nan")},
        ):
            with self.subTest(value=bad):
                self.assertIsNone(parse_window(bad, 300))
        self.assertEqual(parse_window({"percent": 0}, 300), LimitWindow(0.0, 300, None))
        self.assertEqual(parse_window({"percent": 100}, 10080), LimitWindow(100.0, 10080, None))
        self.assertEqual(
            parse_window({"percent": 4, "resetsAt": "not a date"}, 300),
            LimitWindow(4.0, 300, None),
        )


class OpencodeGoReaderTest(unittest.TestCase):
    """The Go reader against faked sources: no network, no subprocess, no crash."""

    def test_unreachable_sources_render_the_unavailable_state(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "***"}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.urllib.request.urlopen", side_effect=OSError("network down")), \
                patch("pixelpet.opencode_rate_limits.shutil.which", return_value=None):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.status, Status.IDLE)
        self.assertEqual(snapshot.backend, "opencode-go")
        self.assertEqual(snapshot.rate_limits, RateLimits(show_used=True))
        self.assertEqual(snapshot.reason, UNAVAILABLE)

    def test_monthly_only_api_response_is_unavailable(self) -> None:
        reader = OpencodeGoRateLimitReader()
        payload = json.dumps({"usage": {"monthly": {"percent": 55, "resetsAt": 3000}}}).encode("utf-8")
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "***"}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.urllib.request.urlopen", return_value=io.BytesIO(payload)), \
                patch("pixelpet.opencode_rate_limits.shutil.which", return_value=None):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.backend, "opencode-go")
        self.assertEqual(snapshot.reason, UNAVAILABLE)

    def test_local_cli_failure_is_unavailable_not_a_crash(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.shutil.which", return_value="/fake/opencode"), \
                patch(
                    "pixelpet.opencode_rate_limits.subprocess.run",
                    side_effect=subprocess.CalledProcessError(1, "opencode"),
                ):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.reason, UNAVAILABLE)

    def test_account_success_skips_the_local_source(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "***"}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch(
                    "pixelpet.opencode_rate_limits.fetch_account_usage",
                    return_value=parse_usage(GO_ACCOUNT_PAYLOAD),
                ), \
                patch("pixelpet.opencode_rate_limits.fetch_local_usage") as local:
            snapshot = reader.current_status()
        self.assertEqual(snapshot.reason, "5H 4% USED (RESET 2M) / WEEK 1% USED (RESET 10M)")
        self.assertFalse(local.called)

    def test_account_failure_falls_back_to_the_local_source(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "test-key"}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.urllib.request.urlopen", side_effect=OSError("network down")) as urlopen, \
                patch(
                    "pixelpet.opencode_rate_limits.fetch_local_usage",
                    return_value=parse_usage({"data": {"go": {"rolling": {"percent": 12}, "weekly": {"percent": 3}}}}),
                ):
            snapshot = reader.current_status()
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, GO_USAGE_URL)
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.assertTrue(
            request.headers.get("User-agent", "").startswith("PixelPet/"),
            "the account request must send a real User-Agent; the Go endpoint answers 403 to urllib's default",
        )
        self.assertEqual(snapshot.reason, "5H 12% USED (RESET --) / WEEK 3% USED (RESET --)")

    def test_missing_api_key_uses_the_local_source_only(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.fetch_account_usage") as account, \
                patch("pixelpet.opencode_rate_limits.fetch_local_usage", return_value=parse_usage(GO_LOCAL_PAYLOAD)):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.reason, "5H 8% USED (RESET --) / WEEK 2% USED (RESET --)")
        self.assertFalse(account.called)

    def test_fetches_are_throttled_to_one_per_minute(self) -> None:
        reader = OpencodeGoRateLimitReader()
        clock = {"now": 1000.0}
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", side_effect=lambda: clock["now"]), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch("pixelpet.opencode_rate_limits.fetch_account_usage") as account, \
                patch("pixelpet.opencode_rate_limits.fetch_local_usage", return_value=parse_usage(GO_LOCAL_PAYLOAD)) as local:
            first = reader.current_status()
            self.assertEqual(local.call_count, 1)
            clock["now"] = 1059.9
            self.assertEqual(reader.current_status().reason, first.reason)
            self.assertEqual(local.call_count, 1)
            clock["now"] = 1060.0
            reader.current_status()
            self.assertEqual(local.call_count, 2)
        self.assertFalse(account.called)

    def test_failed_refetch_keeps_the_last_good_sample(self) -> None:
        reader = OpencodeGoRateLimitReader()
        clock = {"now": 1000.0}
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", side_effect=lambda: clock["now"]), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch(
                    "pixelpet.opencode_rate_limits.fetch_local_usage",
                    side_effect=[parse_usage(GO_LOCAL_PAYLOAD), None],
                ):
            first = reader.current_status()
            self.assertEqual(first.reason, "5H 8% USED (RESET --) / WEEK 2% USED (RESET --)")
            clock["now"] = 1060.0
            self.assertEqual(reader.current_status().reason, first.reason)

    def test_partial_payload_renders_dashes_for_the_missing_meter(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                patch(
                    "pixelpet.opencode_rate_limits.fetch_local_usage",
                    return_value=parse_usage({"usage": {"rolling": {"percent": 4}}}),
                ):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.reason, "5H 4% USED (RESET --) / WEEK --% USED (RESET --)")

    def test_expired_window_shows_dashes_not_zero(self) -> None:
        reader = OpencodeGoRateLimitReader()
        with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                patch("pixelpet.opencode_rate_limits.time.time", return_value=1601.0), \
                patch(
                    "pixelpet.opencode_rate_limits.fetch_local_usage",
                    return_value=parse_usage(GO_ACCOUNT_PAYLOAD),
                ):
            snapshot = reader.current_status()
        self.assertEqual(snapshot.reason, "5H --% USED (RESET NOW) / WEEK 1% USED (RESET 7M)")


class LimitReaderSelectionTest(unittest.TestCase):
    def test_each_provider_gets_its_own_limit_reader(self) -> None:
        expected = {
            "codex_desktop": CodexRateLimitReader,
            "opencode_cli": OpencodeGoRateLimitReader,
            "claude_code": ClaudeRateLimitReader,
            "hermes_agent": HermesRateLimitReader,
        }
        for backend, reader_type in expected.items():
            with self.subTest(backend=backend):
                reader = limit_reader_for_config(RuntimeConfig(limits_backend=backend))
                self.assertIsInstance(reader, reader_type)

    def test_codex_stays_the_default_reader_and_keeps_the_configured_home(self) -> None:
        config = RuntimeConfig(codex_home=Path("/tmp/pixelpet-codex-home"))
        self.assertEqual(config.limits_backend, "codex_desktop")
        reader = limit_reader_for_config(config)
        self.assertIsInstance(reader, CodexRateLimitReader)
        assert isinstance(reader, CodexRateLimitReader)
        self.assertEqual(reader.codex_home, Path("/tmp/pixelpet-codex-home"))

    def test_hermes_theme_with_opencode_backend_still_uses_the_go_reader(self) -> None:
        config = RuntimeConfig(theme="hermes-researcher", limits_backend="opencode_cli")
        self.assertIsInstance(limit_reader_for_config(config), OpencodeGoRateLimitReader)

    def test_hermes_theme_with_default_backend_keeps_hermes_quotas(self) -> None:
        config = RuntimeConfig(theme="hermes-researcher")
        self.assertIsInstance(limit_reader_for_config(config), HermesRateLimitReader)

    def test_recent_limit_reader_shows_go_meters_even_when_hermes_is_most_recent(self) -> None:
        reader = RecentLimitReader(RuntimeConfig(limits_backend="opencode_cli"))
        self.assertIsInstance(reader.regular, OpencodeGoRateLimitReader)
        hermes_state = StatusSnapshot(Status.WORKING, "Hermes working", source="hermes_agent")
        go_snapshot = StatusSnapshot(Status.IDLE, "5H 12% USED (RESET --)", backend="opencode-go")
        with patch.object(reader.state, "current_status", return_value=hermes_state), \
                patch.object(reader.regular, "current_status", return_value=go_snapshot):
            self.assertIs(reader.current_status(), go_snapshot)

    def test_recent_limit_reader_keeps_hermes_quotas_for_the_default_provider(self) -> None:
        reader = RecentLimitReader(RuntimeConfig())
        hermes_state = StatusSnapshot(Status.WORKING, "Hermes working", source="hermes_agent")
        hermes_snapshot = StatusSnapshot(Status.IDLE, "HRS 10% LEFT (RESET --)")
        with patch.object(reader.state, "current_status", return_value=hermes_state), \
                patch.object(reader.hermes, "current_status", return_value=hermes_snapshot):
            self.assertIs(reader.current_status(), hermes_snapshot)


class ProviderSpellingTest(unittest.TestCase):
    def test_config_accepts_every_opencode_go_spelling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            for spelling in ("opencode_cli", "opencode", "opencode-cli", "opencode-go", "opencode_go", "OPENCODE-GO"):
                with self.subTest(spelling=spelling):
                    path.write_text(f'[limits]\nbackend = "{spelling}"\n')
                    self.assertEqual(load_config(path).limits_backend, "opencode_cli")

    def test_config_rejects_unknown_or_spaced_provider_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            for spelling in ("opencode go", "golang", "opencode.ai"):
                with self.subTest(spelling=spelling):
                    path.write_text(f'[limits]\nbackend = "{spelling}"\n')
                    with self.assertRaises(ConfigError):
                        load_config(path)

    def test_cli_accepts_only_the_canonical_limits_backend(self) -> None:
        args = build_parser().parse_args(["run", "--limits-backend", "opencode_cli"])
        self.assertEqual(_config_from_args(args).limits_backend, "opencode_cli")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["run", "--limits-backend", "opencode-go"])


class ProviderConditionalRenderTest(unittest.TestCase):
    """End-to-end through the daemon: the active provider decides which limits reach the panel."""

    @staticmethod
    def daemon_for(limits_backend: str, codex_home: Path, cache: Path) -> PixelPetDaemon:
        config = RuntimeConfig(
            display_mode="rate_limits",
            theme="classic",
            limits_backend=limits_backend,
            codex_home=codex_home,
            dry_run=True,
            marquee=MarqueeConfig(cache_dir=cache),
        )
        daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
        daemon.display = Mock(size=SQUARE_SIZE)
        return daemon

    def test_opencode_go_active_renders_go_limits_not_codex_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex-home"
            write_codex_rollout(home)
            daemon = self.daemon_for("opencode_cli", home, Path(tmp) / "cache")
            with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": ""}), \
                    patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                    patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                    patch(
                        "pixelpet.opencode_rate_limits.fetch_local_usage",
                        return_value=parse_usage(GO_ACCOUNT_PAYLOAD),
                    ):
                snapshot = daemon.state_reader.current_status()
            self.assertEqual(snapshot.backend, "opencode-go")
            self.assertEqual(snapshot.status, Status.IDLE)
            rendered = daemon.render(snapshot)
            self.assertEqual(rendered.message, "5H 4% USED (RESET 2M) / WEEK 1% USED (RESET 10M)")
            for leaked in ("76", "96", "55", "LEFT"):
                self.assertNotIn(leaked, rendered.message)
            self.assertTrue(Path(rendered.path).exists())

    def test_codex_active_renders_codex_limits_exactly_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex-home"
            write_codex_rollout(home)
            daemon = self.daemon_for("codex_desktop", home, Path(tmp) / "cache")
            with patch("pixelpet.codex_rate_limits.time.time", return_value=1400.0):
                snapshot = daemon.state_reader.current_status()
            self.assertEqual(snapshot.backend, "codex")
            rendered = daemon.render(snapshot)
            self.assertEqual(rendered.message, "5H 76% LEFT (RESET 2M) / WEEK 96% LEFT (RESET 10M)")

    def test_opencode_go_failure_shows_dashes_without_leaking_codex_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "codex-home"
            write_codex_rollout(home)
            daemon = self.daemon_for("opencode_cli", home, Path(tmp) / "cache")
            with patch.dict(os.environ, {"OPENCODE_GO_API_KEY": "***"}), \
                    patch("pixelpet.opencode_rate_limits.time.monotonic", return_value=1000.0), \
                    patch("pixelpet.opencode_rate_limits.time.time", return_value=1400.0), \
                    patch("pixelpet.opencode_rate_limits.urllib.request.urlopen", side_effect=OSError("network down")), \
                    patch("pixelpet.opencode_rate_limits.shutil.which", return_value=None):
                snapshot = daemon.state_reader.current_status()
            self.assertEqual(snapshot.backend, "opencode-go")
            rendered = daemon.render(snapshot)
            self.assertEqual(rendered.message, UNAVAILABLE)
            for leaked in ("76", "96", "LEFT"):
                self.assertNotIn(leaked, rendered.message)


if __name__ == "__main__":
    unittest.main()
