from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from pixelpet.assistant_state import RateLimits, SessionUsage, StatusSnapshot
from pixelpet.claude_rate_limits import ClaudeRateLimitReader
from pixelpet.claude_state import ClaudeStateReader, TokenCounter, activity_for_tool
from pixelpet.cli import _config_from_args, build_parser
from pixelpet.config import LIVE_THEMES, QUOTA_THEMES, ConfigError, MarqueeConfig, RuntimeConfig, load_config
from pixelpet.daemon import PixelPetDaemon
from pixelpet.live_themes import quota_pair
from pixelpet.pet_pack import load_pet
from pixelpet.rate_limit_display import render_rate_limits
from pixelpet.status import Status

NOW = 1_800_000_000


def iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def assistant(*blocks: dict, at: int = NOW - 5, message_id: str = "m1", **extra) -> dict:
    usage = {"input_tokens": 100, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 9999, "output_tokens": 50}
    return {"type": "assistant", "timestamp": iso(at), "message": {"id": message_id, "content": list(blocks), "usage": usage}, **extra}


def user(*blocks: dict, at: int = NOW - 5) -> dict:
    return {"type": "user", "timestamp": iso(at), "message": {"content": list(blocks)}}


def tool(name: str, tool_id: str = "t1", **arguments) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": arguments}


TEXT = {"type": "text", "text": "hello"}
RESULT = {"type": "tool_result", "tool_use_id": "t1"}


class ClaudeHomeTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / ".claude"
        (self.home / "sessions").mkdir(parents=True)
        (self.home / "projects" / "-work").mkdir(parents=True)

    def session(self, events=(), *, pid: int = 1, **fields) -> Path:
        data = {"pid": pid, "sessionId": f"s{pid}", "statusUpdatedAt": (NOW - 60) * 1000, **fields}
        (self.home / "sessions" / f"{pid}.json").write_text(json.dumps(data))
        path = self.home / "projects" / "-work" / f"s{pid}.jsonl"
        path.write_text("".join(json.dumps(event) + "\n" for event in events))
        return path

    def status(self, alive=lambda pid: True) -> StatusSnapshot:
        return ClaudeStateReader(self.home, 30, now_ms=lambda: NOW * 1000, is_alive=alive).current_status()

    def usage(self, short=9, weekly=17, resets=NOW + 600, **root) -> None:
        (self.root / ".claude.json").write_text(json.dumps({
            "cachedUsageUtilization": {
                "fetchedAtMs": NOW * 1000,
                "accountUuid": "me",
                "utilization": {
                    "five_hour": {"utilization": short, "resets_at": iso(resets)},
                    "seven_day": {"utilization": weekly, "resets_at": iso(NOW + 7200)},
                },
            },
            **root,
        }))


class ClaudeStateTest(ClaudeHomeTest):
    def test_session_states(self) -> None:
        call = assistant(tool("Bash", command="npm test"))
        ask = assistant(tool("AskUserQuestion"))
        plan = assistant(tool("ExitPlanMode"))
        cases = (
            ("busy", None, [call], Status.WORKING, "RUNNING TESTS"),
            ("busy", None, [call, user(RESULT)], Status.WORKING, "THINKING"),
            ("busy", None, [call, user(TEXT)], Status.WORKING, "THINKING"),
            ("busy", None, [], Status.WORKING, "THINKING"),
            ("busy", None, [ask], Status.NEEDS_INPUT, "WAITING INPUT"),
            ("waiting", "permission prompt", [call], Status.PERMISSION_REQUIRED, "APPROVAL"),
            ("waiting", None, [call], Status.PERMISSION_REQUIRED, "APPROVAL"),
            ("waiting", "input needed", [], Status.NEEDS_INPUT, "WAITING INPUT"),
            ("waiting", "dialog open", [plan], Status.PERMISSION_REQUIRED, "APPROVAL"),
            ("idle", None, [assistant(TEXT)], Status.DONE, "DONE"),
            ("idle", None, [assistant(TEXT, at=NOW - 31)], Status.IDLE, "IDLE"),
            ("idle", None, [assistant(TEXT), user(TEXT)], Status.IDLE, "IDLE"),
            ("idle", None, [assistant(TEXT, isApiErrorMessage=True)], Status.FAILED_OFFLINE, "FAILED"),
            ("idle", None, [], Status.IDLE, "IDLE"),
        )
        for state, waiting_for, events, status, activity in cases:
            with self.subTest(state=state, waiting_for=waiting_for, status=status):
                self.session(events, status=state, waitingFor=waiting_for)
                snapshot = self.status()
                self.assertEqual((snapshot.status, snapshot.activity), (status, activity))
                self.assertEqual(snapshot.backend, "claude")

    def test_active_session_outranks_newer_idle_one_and_approval_outranks_both(self) -> None:
        self.session([], pid=1, status="busy", statusUpdatedAt=(NOW - 500) * 1000)
        self.session([], pid=2, status="idle", statusUpdatedAt=NOW * 1000)
        self.assertEqual(self.status().thread_id, "s1")
        self.session([], pid=3, status="waiting", statusUpdatedAt=(NOW - 900) * 1000)
        self.assertEqual(self.status().thread_id, "s3")

    def test_dead_and_malformed_sessions_are_ignored(self) -> None:
        self.session([], status="busy")
        (self.home / "sessions" / "9.json").write_text("{")
        self.assertEqual(self.status(alive=lambda pid: False).status, Status.IDLE)
        self.assertEqual(ClaudeStateReader(self.root / "missing").current_status().status, Status.FAILED_OFFLINE)

    def test_title_prefers_generated_title(self) -> None:
        self.session([{"type": "ai-title", "aiTitle": "Fix login"}], status="busy", name="other")
        self.assertEqual(self.status().title, "Fix login")
        self.session([], status="busy", name="work-92", nameSource="derived")
        self.assertIsNone(self.status().title)
        self.session([], status="busy", name="my-name")
        self.assertEqual(self.status().title, "my-name")

    def test_tokens_count_each_response_once_and_follow_appends(self) -> None:
        path = self.session([assistant(TEXT), assistant(tool("Read"))], status="busy")
        self.assertEqual(self.status().usage, SessionUsage(1150))
        counter = TokenCounter(path)
        self.assertEqual(counter.total(), 1150)
        line = json.dumps(assistant(TEXT, message_id="m2"))
        with path.open("a") as handle:
            handle.write(line[:40])
        self.assertEqual(counter.total(), 1150)
        with path.open("a") as handle:
            handle.write(line[40:] + "\n")
        self.assertEqual(counter.total(), 2300)

    def test_tool_activity(self) -> None:
        for call, expected in (
            (tool("Bash", command="cd ~/app && git status"), "CHECKING GIT"),
            (tool("Edit"), "PATCHING"),
            (tool("Agent"), "SUBAGENT"),
            (tool("mcp__server__thing"), "USING TOOL"),
        ):
            self.assertEqual(activity_for_tool(call), expected)


class ClaudeLimitsTest(ClaudeHomeTest):
    def limits(self, reader=None) -> RateLimits | None:
        with patch("pixelpet.claude_rate_limits.time.time", return_value=NOW):
            return (reader or ClaudeRateLimitReader(self.home)).current_status().rate_limits

    def test_reads_cached_usage(self) -> None:
        self.assertEqual(self.limits(), RateLimits(show_used=True))
        self.usage()
        self.assertEqual(self.limits(), RateLimits("5H", 91, 83, 10, 120, show_used=True))
        self.usage(resets=NOW - 1)
        self.assertEqual(self.limits(), RateLimits("5H", None, 83, 0, 120, show_used=True))
        self.usage(short=104, weekly=None)
        self.assertEqual(self.limits(), RateLimits("5H", 0, None, 10, None, show_used=True))
        self.usage(oauthAccount={"accountUuid": "someone-else"})
        self.assertEqual(self.limits(), RateLimits(show_used=True))

    def test_shows_quota_used_like_claude_code(self) -> None:
        self.usage(short=17, weekly=18)
        limits = self.limits()
        self.assertEqual((limits.short_shown, limits.weekly_shown), (17, 18))
        self.assertIn("17% USED", limits.summary())
        self.assertEqual(quota_pair(limits), "17% 18%")
        self.assertIsNone(RateLimits(show_used=True).short_shown)
        bars = []
        for used in (0, 50, 100):
            path = render_rate_limits(RateLimits("5H", 100 - used, 50, show_used=True), self.root, "classic").path
            with Image.open(path) as image:
                row = [image.convert("RGB").getpixel((x, 13)) for x in range(32)]
            bars.append(sum(pixel != (24, 34, 43) for pixel in row))
        self.assertEqual(bars, [0, 16, 32])

    def test_keeps_last_sample_during_a_partial_write(self) -> None:
        self.usage()
        reader = ClaudeRateLimitReader(self.home)
        before = self.limits(reader)
        (self.root / ".claude.json").write_text('{"cached')
        self.assertEqual(self.limits(reader), before)


class ClaudeThemesTest(ClaudeHomeTest):
    def test_every_theme_shows_claude_limits_on_both_panels(self) -> None:
        self.usage()
        self.session([assistant(tool("Read"))], status="busy")
        for theme in QUOTA_THEMES:
            for size in ((32, 32), (64, 16)):
                with self.subTest(theme=theme, size=size), patch(
                    "pixelpet.claude_rate_limits.time.time", return_value=NOW
                ), patch("pixelpet.claude_state.process_is_alive", return_value=True):
                    config = RuntimeConfig(
                        theme=theme, display_mode="rate_limits", dry_run=True, pet_id="hal",
                        limits_backend="claude_code", claude_home=self.home,
                        marquee=MarqueeConfig(cache_dir=self.root / "cache"),
                    )
                    daemon = PixelPetDaemon.from_config(config, load_pet("hal", config.assets_dir))
                    daemon.display = Mock(size=size)
                    snapshot = daemon.state_reader.current_status()
                    self.assertEqual(snapshot.backend, "claude")
                    expected = Status.WORKING if theme in LIVE_THEMES else Status.IDLE
                    self.assertEqual(snapshot.status, expected)
                    first = daemon.render(snapshot)
                    with Image.open(first.path) as image:
                        self.assertEqual(image.size, size)
                    self.usage(short=50)
                    changed = daemon.render(daemon.state_reader.current_status())
                    self.assertNotEqual(first.key, changed.key)
                    self.usage()


class ClaudeConfigTest(unittest.TestCase):
    def test_config_and_cli_select_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[assistant]\nbackend = "claude"\n[limits]\nbackend = "claude"\n[claude]\nhome = "/tmp/claude"\n')
            config = load_config(path)
            self.assertEqual(config.assistant_backends, ("claude_code",))
            self.assertEqual((config.limits_backend, config.claude_home), ("claude_code", Path("/tmp/claude")))
            args = build_parser().parse_args(
                ["run", "--config", str(path), "--limits-backend", "codex_desktop", "--claude-home", "/tmp/other"]
            )
            config = _config_from_args(args)
            self.assertEqual((config.limits_backend, config.claude_home), ("codex_desktop", Path("/tmp/other")))
            path.write_text('[limits]\nbackend = "vscode"\n')
            with self.assertRaises(ConfigError):
                load_config(path)
            path.write_text('[limits]\nbackend = "opencode-go"\n')
            self.assertEqual(load_config(path).limits_backend, "opencode_cli")
            path.write_text("")
            self.assertEqual(load_config(path).limits_backend, "codex_desktop")


if __name__ == "__main__":
    unittest.main()
