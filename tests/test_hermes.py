import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from pixelpet.assistant_state import RateLimits, StatusSnapshot
from pixelpet.config import RuntimeConfig
from pixelpet.daemon import RecentLimitReader, multi_status_sort_key
from pixelpet.hermes_rate_limits import parse_usage
from pixelpet.hermes_state import HermesStateReader
from pixelpet.status import Status
from pixelpet.live_themes import live_text


class HermesTest(unittest.TestCase):
    def test_usage_remaining_and_expiration(self):
        sample = parse_usage({"windows": [
            {"label": "Weekly", "used_percent": 78, "resets_at": 2000},
            {"label": "Session", "used_percent": 32, "resets_at": 1000},
        ]})
        limits = sample.display(500)
        self.assertEqual((limits.short_shown, limits.weekly_shown), (68, 22))
        self.assertIsNone(sample.display(1000).short_remaining)

    def test_profile_activity_and_idle_timestamp(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            profile = home / "profiles" / "engineer"
            profile.mkdir(parents=True)
            now = time.time() - 300
            with closing(sqlite3.connect(profile / "state.db")) as db, db:
                db.execute("CREATE TABLE sessions (id TEXT, started_at REAL, ended_at REAL, last_activity_at REAL, message_count INT)")
                db.execute("INSERT INTO sessions VALUES ('session', ?, NULL, ?, 1)", (now, now))
            reader = HermesStateReader(home)
            with patch("pixelpet.hermes_state.gateway_work", return_value=[]):
                idle = reader.current_status()
            self.assertEqual(idle.status, Status.IDLE)
            self.assertEqual(idle.title, "engineer")
            self.assertEqual(idle.updated_at_ms, int(now * 1000))
            with patch("pixelpet.hermes_state.gateway_work", side_effect=lambda path: [
                {"kind": "chat", "session": "agent:engineer:local:dm:session", "current_tool": "terminal"}
            ] if path == home else []):
                active = reader.current_status()
            self.assertEqual(active.status, Status.WORKING)
            self.assertEqual(active.activity, "engineer terminal")
            top, _, _ = live_text("radar", active, RateLimits())
            self.assertIn("ENGINEER", top)
            self.assertIn("TERMINAL", top)
            self.assertGreater(multi_status_sort_key(active), multi_status_sort_key(
                StatusSnapshot(Status.IDLE, "idle", updated_at_ms=active.updated_at_ms + 1)))

    def test_idle_uses_limits_from_most_recent_assistant(self):
        reader = RecentLimitReader(RuntimeConfig())
        hermes = StatusSnapshot(Status.IDLE, "Hermes idle", source="hermes_agent")
        codex = StatusSnapshot(Status.IDLE, "Codex idle", source="codex_desktop")
        with patch.object(reader.state, "current_status", side_effect=[hermes, codex]), \
                patch.object(reader.hermes, "current_status", return_value=hermes), \
                patch.object(reader.regular, "current_status", return_value=codex):
            self.assertIs(reader.current_status(), hermes)
            self.assertIs(reader.current_status(), codex)


if __name__ == "__main__":
    unittest.main()
