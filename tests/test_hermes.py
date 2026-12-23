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


class HermesRoleSpriteTest(unittest.TestCase):
    """Every configured role must resolve to its own artwork in every Hermes theme."""

    ROLES = ["Hermes", "orchestrator", "engineer", "researcher", "analyst", "reviewer", "writer", "bills"]

    def daemon(self, root: Path, size=(32, 32)):
        from unittest.mock import Mock
        from pixelpet.config import MarqueeConfig
        from pixelpet.daemon import PixelPetDaemon
        from pixelpet.pet_pack import load_pet

        config = RuntimeConfig(theme="hermes", display_mode="rate_limits", dry_run=True,
                               marquee=MarqueeConfig(cache_dir=root / "cache"))
        daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
        daemon.display = Mock(size=size)
        daemon.limit_reader = Mock()
        daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81, 60, 120)
        return daemon

    @staticmethod
    def sprite_bytes(path: Path, size=(32, 32)) -> bytes:
        from PIL import Image

        with Image.open(path) as gif:
            frame = gif.convert("RGB")
        box = (0, 0, 16, 16) if size == (64, 16) else (10, 10, 32, 32)
        return frame.crop(box).tobytes()

    def test_role_normalization_accepts_aliases_case_and_whitespace(self):
        from pixelpet.hermes_roles import hermes_profile_name, normalize_hermes_role

        for spelling in ("analyst", "Analyst", "ANALYST", " hermes-analyst ", "hermes-analyst", "analyst~"):
            with self.subTest(spelling=spelling):
                self.assertEqual(normalize_hermes_role(spelling), "analyst")
        for spelling in ("Hermes", "default", "main", "main~", "hermes", " HERMES "):
            with self.subTest(spelling=spelling):
                self.assertEqual(normalize_hermes_role(spelling), "hermes")
                self.assertEqual(hermes_profile_name(spelling), "Hermes")
        self.assertEqual(normalize_hermes_role("not-a-role"), "hermes")

    def test_every_configured_role_has_its_own_sprite_in_every_state(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            for size in ((32, 32), (64, 16)):
                daemon.display.size = size
                for status in (Status.WORKING, Status.NEEDS_INPUT, Status.PERMISSION_REQUIRED,
                               Status.DONE, Status.FAILED_OFFLINE):
                    seen = {}
                    for role in self.ROLES:
                        rendered = daemon.render(StatusSnapshot(status, "x", title=role, backend="hermes"))
                        digest = self.sprite_bytes(rendered.path, size)
                        self.assertNotIn(digest, seen, f"{role} shares artwork with {seen.get(digest)} ({status} @ {size})")
                        seen[digest] = role
                    self.assertEqual(len(seen), len(self.ROLES))

    def test_fixed_theme_follows_the_active_agent(self):
        with tempfile.TemporaryDirectory() as root:
            for theme in ("hermes-analyst", "hermes-researcher", "hermes-bills", "hermes-engineer"):
                with self.subTest(theme=theme):
                    daemon = self.daemon(Path(root))
                    from dataclasses import replace
                    daemon.config = replace(daemon.config, theme=theme)
                    sprites = {
                        role: self.sprite_bytes(daemon.render(
                            StatusSnapshot(Status.WORKING, "x", title=role, backend="hermes")).path)
                        for role in self.ROLES
                    }
                    self.assertEqual(len(set(sprites.values())), len(self.ROLES))

    def test_idle_and_unknown_agents_use_the_intended_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            idle = {
                role: self.sprite_bytes(daemon.render(
                    StatusSnapshot(Status.IDLE, "idle", title=role, backend="hermes")).path)
                for role in self.ROLES
            }
            # Idle keeps the default Hermes artwork for every role.
            self.assertEqual(len(set(idle.values())), 1)
            unknown = self.sprite_bytes(daemon.render(
                StatusSnapshot(Status.WORKING, "x", title="unconfigured-profile", backend="hermes")).path)
            hermes = self.sprite_bytes(daemon.render(
                StatusSnapshot(Status.WORKING, "x", title="Hermes", backend="hermes")).path)
            self.assertEqual(unknown, hermes)

    def test_agent_transitions_never_reuse_the_previous_agent_render(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root), size=(64, 16))
            keys, sprites = {}, {}
            for role in ("analyst", "researcher", "analyst", "engineer", "Hermes", "analyst"):
                rendered = daemon.render(StatusSnapshot(Status.WORKING, "x", title=role, backend="hermes"))
                keys.setdefault(role, set()).add(rendered.key)
                sprites.setdefault(role, set()).add(self.sprite_bytes(rendered.path, (64, 16)))
            self.assertEqual({role: len(values) for role, values in keys.items()},
                             {role: 1 for role in keys})
            self.assertEqual({role: len(values) for role, values in sprites.items()},
                             {role: 1 for role in sprites})
            self.assertEqual(len({next(iter(values)) for values in sprites.values()}), len(sprites))

    def test_reader_normalizes_profile_spellings(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            reader = HermesStateReader(home, 5)
            cases = {" Analyst ": "analyst", "main~": "Hermes", "HERMES-ENGINEER": "engineer",
                     "default": "Hermes", "bills~": "bills"}
            for given, expected in cases.items():
                unit = {"kind": "chat", "profile": given, "session": f"agent:{expected}:s", "model": "m"}
                with self.subTest(profile=given), \
                        patch("pixelpet.hermes_state.gateway_work", side_effect=lambda path, u=unit: [u] if path == home else []), \
                        patch("pixelpet.hermes_state.time.time", return_value=1000.0):
                    reader._previous_active = None
                    self.assertEqual(reader.current_status().title, expected)

    def test_reconnect_forgets_the_previous_agent_render(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from pixelpet.config import MarqueeConfig
        from pixelpet.daemon import PixelPetDaemon
        from pixelpet.pet_pack import load_pet

        with tempfile.TemporaryDirectory() as root:
            config = RuntimeConfig(theme="hermes", display_mode="rate_limits", dry_run=True,
                                   marquee=MarqueeConfig(cache_dir=Path(root)))
            daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
            daemon.display = Mock(size=(32, 32), disconnect=AsyncMock())
            daemon.limit_reader = Mock()
            daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81)
            analyst = daemon.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            daemon.current_snapshot = StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes")
            daemon.current_rendered = analyst
            daemon.last_render_key = analyst.key
            asyncio.run(daemon.drop_connection())
            self.assertIsNone(daemon.current_rendered)
            self.assertIsNone(daemon.current_snapshot)
            self.assertIsNone(daemon.last_render_key)
            engineer = daemon.render(StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"))
            self.assertNotEqual(engineer.key, analyst.key)
            self.assertNotEqual(self.sprite_bytes(engineer.path), self.sprite_bytes(analyst.path))

    def test_missing_role_assets_fall_back_instead_of_crashing(self):
        from unittest.mock import Mock
        from pixelpet.config import MarqueeConfig, default_assets_dir
        from pixelpet.daemon import PixelPetDaemon
        from pixelpet.pet_pack import load_pet

        with tempfile.TemporaryDirectory() as root:
            empty = Path(root) / "empty-assets"
            config = RuntimeConfig(theme="hermes-engineer", display_mode="rate_limits", dry_run=True,
                                   assets_dir=empty, marquee=MarqueeConfig(cache_dir=Path(root) / "cache"))
            daemon = PixelPetDaemon.from_config(config, load_pet("hal", default_assets_dir()))
            daemon.display = Mock(size=(32, 32))
            daemon.limit_reader = Mock()
            daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81)
            with self.assertWarns(RuntimeWarning):
                rendered = daemon.render(StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"))
            self.assertTrue(rendered.path.exists())


if __name__ == "__main__":
    unittest.main()
