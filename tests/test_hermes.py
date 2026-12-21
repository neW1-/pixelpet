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


class HermesPetTest(unittest.TestCase):
    def test_live_model_and_quick_completion(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            reader = HermesStateReader(home, 5)
            with patch("pixelpet.hermes_state.gateway_work", side_effect=[
                [{"kind": "chat", "session": "agent:engineer:local:dm:session",
                  "model": "gpt-6.3-astra", "current_tool": "terminal"}], [], []
            ]), patch("pixelpet.hermes_state.time.time", side_effect=[100, 103, 109]):
                working = reader.current_status()
                finished = reader.current_status()
                idle = reader.current_status()
            self.assertEqual((working.title, working.model), ("engineer", "gpt-6.3-astra"))
            self.assertEqual((finished.status, finished.title), (Status.DONE, "engineer"))
            self.assertEqual(idle.status, Status.IDLE)

    def test_kanban_worker_and_parallel_gateway_profiles_rotate(self):
        import os
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            profile = home / "profiles" / "engineer"
            profile.mkdir(parents=True)
            with closing(sqlite3.connect(profile / "state.db")) as db, db:
                db.execute("CREATE TABLE sessions (id TEXT, model TEXT, started_at REAL, ended_at REAL, message_count INT)")
                db.execute("INSERT INTO sessions VALUES ('worker-session', 'gpt-6.3-astra', 1, NULL, 1)")
            with closing(sqlite3.connect(home / "kanban.db")) as db, db:
                db.execute("CREATE TABLE tasks (assignee TEXT, session_id TEXT, model_override TEXT, status TEXT, current_run_id INT)")
                db.execute("CREATE TABLE task_runs (id INT, worker_pid INT, ended_at REAL)")
                db.execute("INSERT INTO tasks VALUES ('engineer', 'worker-session', NULL, 'running', 1)")
                db.execute("INSERT INTO task_runs VALUES (1, ?, NULL)", (os.getpid(),))
            reader = HermesStateReader(home, 5)
            with patch("pixelpet.hermes_state.gateway_work", side_effect=lambda path: [
                {"kind": "chat", "session": "agent:writer:local:dm:session", "model": "gpt-6.2-sol"}
            ] if path == home else []), patch("pixelpet.hermes_state.time.time", side_effect=[24, 36]):
                engineer = reader.current_status()
                writer = reader.current_status()
            self.assertEqual((engineer.title, engineer.model), ("engineer", "gpt-6.3-astra"))
            self.assertEqual((writer.title, writer.model), ("writer", "gpt-6.2-sol"))

    def test_role_artwork_model_and_default_idle_on_both_panels(self):
        from unittest.mock import Mock
        from PIL import Image
        from pixelpet.config import MarqueeConfig
        from pixelpet.daemon import PixelPetDaemon
        from pixelpet.pet_pack import load_pet

        with tempfile.TemporaryDirectory() as root:
            config = RuntimeConfig(theme="hermes", display_mode="rate_limits", dry_run=True,
                                   marquee=MarqueeConfig(cache_dir=Path(root)))
            daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id))
            daemon.limit_reader = Mock()
            daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81, 60, 120)
            for size in ((32, 32), (64, 16)):
                daemon.display = Mock(size=size)
                work = daemon.render(StatusSnapshot(Status.WORKING, "working", title="engineer",
                                                     model="gpt-6.3-astra", backend="hermes"))
                idle = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="engineer",
                                                     model="gpt-6-luna", backend="hermes"))
                self.assertIn("ENGINEER / GPT-6.3-ASTRA", work.message)
                self.assertTrue(idle.message.startswith("HERMES / GPT-6-LUNA"))
                self.assertIn("H 1H00M / W 2H00M", idle.message)
                self.assertNotEqual(work.key, idle.key)
                for rendered in (work, idle):
                    with Image.open(rendered.path) as gif:
                        self.assertEqual(gif.size, size)
                        self.assertGreater(gif.n_frames, 1)


if __name__ == "__main__":
    unittest.main()
