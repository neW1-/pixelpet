import asyncio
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


    def test_static_idle_screen_uses_the_logo_girl_for_every_hermes_theme(self):
        from pixelpet.config import HERMES_THEMES
        from pixelpet.rate_limit_display import render_rate_limits

        with tempfile.TemporaryDirectory() as root:
            limits = RateLimits("5H", 100, 81, 60, 120)
            rendered = {theme: render_rate_limits(limits, Path(root), theme) for theme in HERMES_THEMES}
            # One shared idle frame: no Hermes theme can keep its own role art here.
            self.assertEqual(len({item.key for item in rendered.values()}), 1)
            for theme, item in rendered.items():
                with self.subTest(theme=theme):
                    self.assertTrue(item.message.startswith("HERMES /"), item.message)
                    self.assertIn("H 1H00M / W 2H00M", item.message)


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

    def test_configured_roles_cover_every_hermes_theme(self):
        from pixelpet.config import HERMES_THEMES
        from pixelpet.hermes_roles import DEFAULT_ROLE, HERMES_ROLES

        self.assertEqual(HERMES_ROLES, (DEFAULT_ROLE, *(theme.removeprefix("hermes-") for theme in HERMES_THEMES
                                                         if theme.startswith("hermes-"))))
        self.assertEqual(set(HERMES_ROLES),
                         {"hermes", "orchestrator", "engineer", "reviewer", "researcher", "analyst", "writer", "bills"})

    def test_every_role_maps_to_its_own_sprite_asset(self):
        from pixelpet.hermes_display import hermes_sprite
        from pixelpet.hermes_roles import HERMES_ROLES
        from pixelpet.pet_pack import load_pet
        from pixelpet.status import REQUIRED_STATUSES

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            assets = daemon.config.assets_dir
            for role in HERMES_ROLES:
                with self.subTest(role=role):
                    self.assertEqual(load_pet(f"hermes-{role}", assets).pet_id, f"hermes-{role}")
            for status in REQUIRED_STATUSES:
                sources = {}
                for role in HERMES_ROLES:
                    source = hermes_sprite(role, status, assets)
                    self.assertEqual(source.parent.parent.name, f"hermes-{role}")
                    self.assertTrue(source.is_file())
                    sources[role] = source.resolve()
                self.assertEqual(len(set(sources.values())), len(HERMES_ROLES), f"shared artwork for {status}")

    def test_role_sprites_stay_visually_distinct(self):
        from itertools import combinations

        from pixelpet.hermes_display import hermes_sprite
        from pixelpet.hermes_roles import HERMES_ROLES
        from pixelpet.status import REQUIRED_STATUSES

        # Worst measured pair is 0.64 IoU; the pre-fix analyst/bills pair was ~0.94.
        threshold = 0.85
        with tempfile.TemporaryDirectory() as root:
            assets = self.daemon(Path(root)).config.assets_dir
            for status in REQUIRED_STATUSES:
                for size in ((32, 32), (64, 16)):
                    masks = {role: self.sprite_mask(hermes_sprite(role, status, assets), size) for role in HERMES_ROLES}
                    for left, right in combinations(HERMES_ROLES, 2):
                        union = len(masks[left] | masks[right])
                        iou = len(masks[left] & masks[right]) / union if union else 1.0
                        with self.subTest(status=status, size=size, pair=(left, right)):
                            self.assertLessEqual(iou, threshold, f"{left} and {right} look alike ({iou:.3f})")

    def test_every_role_accepts_its_profile_theme_and_gateway_spellings(self):
        from pixelpet.hermes_roles import (
            HERMES_ROLES, canonical_hermes_role, configured_hermes_role, hermes_profile_name, normalize_hermes_role,
        )

        for role in HERMES_ROLES:
            spellings = [role, role.upper(), f" {role} ", f"hermes-{role}", f"HERMES-{role.upper()}",
                         f"{role}~", f" hermes-{role}~ "]
            for spelling in spellings:
                with self.subTest(role=role, spelling=spelling):
                    self.assertEqual(canonical_hermes_role(spelling), role)
                    self.assertEqual(configured_hermes_role(spelling), role)
                    self.assertEqual(normalize_hermes_role(spelling), role)
        for spelling in ("Hermes", "default", "main", "main~", "hermes", " HERMES ", "", None):
            with self.subTest(default=spelling):
                self.assertEqual(normalize_hermes_role(spelling), "hermes")
                self.assertEqual(hermes_profile_name(spelling), "Hermes")
        self.assertIsNone(configured_hermes_role("unconfigured-profile"))
        self.assertEqual(normalize_hermes_role("unconfigured-profile"), "hermes")
        self.assertEqual(hermes_profile_name("unconfigured-profile"), "unconfigured-profile")

    def test_reader_titles_every_profile_with_its_role_name(self):
        from pixelpet.hermes_roles import HERMES_ROLES, hermes_profile_name

        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            for role in HERMES_ROLES:
                unit = {"kind": "chat", "profile": role, "session": f"agent:{role}:s", "model": "m"}
                with self.subTest(role=role), \
                        patch("pixelpet.hermes_state.gateway_work", side_effect=lambda path, u=unit: [u] if path == home else []), \
                        patch("pixelpet.hermes_state.time.time", return_value=1000.0):
                    reader = HermesStateReader(home, 5)
                    self.assertEqual(reader.current_status().title, hermes_profile_name(role))

    def test_concurrent_agents_rotate_by_window_and_waiting_wins(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            reader = HermesStateReader(home, 5)
            analyst = {"kind": "chat", "profile": "analyst", "session": "agent:analyst:s", "model": "m1"}
            researcher = {"kind": "chat", "profile": "researcher", "session": "agent:researcher:s", "model": "m2"}
            with patch("pixelpet.hermes_state.gateway_work",
                       side_effect=lambda path: [analyst, researcher] if path == home else []):
                with patch("pixelpet.hermes_state.time.time", return_value=0.0):
                    first = reader.current_status()
                with patch("pixelpet.hermes_state.time.time", return_value=12.0):
                    second = reader.current_status()
                with patch("pixelpet.hermes_state.time.time", return_value=24.0):
                    wrapped = reader.current_status()
            self.assertEqual([snap.title for snap in (first, second, wrapped)], ["analyst", "researcher", "analyst"])

            waiting = dict(researcher, waiting_for_user=True)
            with patch("pixelpet.hermes_state.gateway_work",
                       side_effect=lambda path: [analyst, waiting] if path == home else []):
                for now in (0.0, 12.0, 24.0):
                    with patch("pixelpet.hermes_state.time.time", return_value=now):
                        snap = reader.current_status()
                    self.assertEqual((snap.title, snap.status), ("researcher", Status.NEEDS_INPUT))

    def test_reader_prefers_the_agent_that_has_a_live_model(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            reader = HermesStateReader(home, 5)
            unknown = {"kind": "chat", "profile": "writer", "session": "agent:writer:s"}
            known = dict(unknown, model="gpt-6.3-astra")
            with patch("pixelpet.hermes_state.gateway_work",
                       side_effect=lambda path: [unknown, known] if path == home else []), \
                    patch("pixelpet.hermes_state.time.time", return_value=0.0):
                snap = reader.current_status()
            self.assertEqual((snap.title, snap.model), ("writer", "gpt-6.3-astra"))

    def test_reader_keeps_the_finished_agent_briefly_then_goes_idle(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            reader = HermesStateReader(home, 5)
            unit = {"kind": "chat", "profile": "analyst", "session": "agent:analyst:s", "model": "m"}
            with patch("pixelpet.hermes_state.gateway_work", side_effect=[[unit], [], []]), \
                    patch("pixelpet.hermes_state.time.time", side_effect=[100, 103, 109]):
                working = reader.current_status()
                done = reader.current_status()
                idle = reader.current_status()
            self.assertEqual((working.status, working.title), (Status.WORKING, "analyst"))
            self.assertEqual((done.status, done.title), (Status.DONE, "analyst"))
            self.assertEqual(idle.status, Status.IDLE)

    def test_tick_follows_agent_changes_and_only_resends_new_renders(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root), size=(64, 16))
            display = RecordingDisplay(size=(64, 16))
            clock = FakeClock()
            daemon.display, daemon.now = display, clock.now
            daemon.state_reader = SequenceReader([
                StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"),
                StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"),
                StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"),
            ])
            for _ in range(3):
                asyncio.run(daemon.tick())
                clock.advance(daemon.config.poll_seconds)
            sprites = [self.sprite_bytes(path, (64, 16)) for path in display.paths]
            self.assertEqual(len(sprites), 3)
            self.assertEqual(sprites[0], sprites[2])
            self.assertNotEqual(sprites[0], sprites[1])

    def test_fixed_theme_tick_follows_the_active_agent(self):
        from dataclasses import replace

        from pixelpet.hermes_display import hermes_sprite

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            daemon.config = replace(daemon.config, theme="hermes-analyst")
            display = RecordingDisplay()
            clock = FakeClock()
            daemon.display, daemon.now = display, clock.now
            daemon.state_reader = SequenceReader([
                StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"),
                StatusSnapshot(Status.WORKING, "x", title="researcher", backend="hermes"),
            ])
            for _ in range(2):
                asyncio.run(daemon.tick())
                clock.advance(daemon.config.poll_seconds)
            expected = [
                self.asset_sprite(hermes_sprite(role, Status.WORKING, daemon.config.assets_dir))
                for role in ("engineer", "researcher")
            ]
            self.assertEqual([self.sprite_bytes(path) for path in display.paths], expected)

    def test_render_cache_is_deterministic_and_keyed_by_role(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            first = self.daemon(Path(root))
            analyst = first.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            again = first.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            engineer = first.render(StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"))
            self.assertEqual((again.key, again.path), (analyst.key, analyst.path))
            self.assertNotEqual(engineer.key, analyst.key)
            # A fresh daemon reuses the cached frame, and a separate cache still produces the same render.
            second = self.daemon(Path(root))
            self.assertEqual(second.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes")).path,
                             analyst.path)
            third = self.daemon(Path(other))
            rebuilt = third.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            self.assertEqual(rebuilt.key, analyst.key)
            self.assertEqual(self.sprite_bytes(rebuilt.path), self.sprite_bytes(analyst.path))

    def test_reconfigure_forgets_the_cached_render(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            daemon.current_snapshot = StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes")
            daemon.current_rendered = daemon.render(daemon.current_snapshot)
            asyncio.run(daemon.reconfigure(daemon.config, daemon.pet, connect=False))
            self.assertIsNone(daemon.current_rendered)

    def test_idle_after_work_falls_back_to_the_theme_artwork(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root), size=(64, 16))
            done = daemon.render(StatusSnapshot(Status.DONE, "x", title="analyst", backend="hermes"))
            done_default = daemon.render(StatusSnapshot(Status.DONE, "x", title="Hermes", backend="hermes"))
            idle = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes"))
            idle_default = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="Hermes", backend="hermes"))
            # A finished agent still shows its own artwork...
            self.assertNotEqual(self.sprite_bytes(done.path, (64, 16)), self.sprite_bytes(done_default.path, (64, 16)))
            # ...while idle returns to the selected theme's default artwork.
            self.assertEqual(self.sprite_bytes(idle.path, (64, 16)), self.sprite_bytes(idle_default.path, (64, 16)))
            self.assertNotEqual(idle.key, done.key)

    def idle_reference(self, root: Path, size=(32, 32)) -> bytes:
        """The canonical idle frame: theme ``hermes`` showing the logo girl."""
        daemon = self.daemon(root, size=size)
        rendered = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="Hermes", backend="hermes"))
        return self.sprite_bytes(rendered.path, size)

    def test_every_theme_shows_the_logo_girl_when_idle(self):
        from dataclasses import replace

        from pixelpet.config import HERMES_THEMES

        with tempfile.TemporaryDirectory() as root:
            for size in ((32, 32), (64, 16)):
                girl = self.idle_reference(Path(root), size)
                idle_keys, idle_sprites = set(), set()
                for theme in HERMES_THEMES:
                    daemon = self.daemon(Path(root), size=size)
                    daemon.config = replace(daemon.config, theme=theme)
                    for title in (theme.removeprefix("hermes-"), "bills", "Hermes"):
                        rendered = daemon.render(StatusSnapshot(Status.IDLE, "idle", title=title, backend="hermes"))
                        idle_keys.add(rendered.key)
                        idle_sprites.add(self.sprite_bytes(rendered.path, size))
                with self.subTest(size=size):
                    self.assertEqual(idle_sprites, {girl})
                    # Idle is theme-independent: one shared frame, so no theme can keep its own art.
                    self.assertEqual(len(idle_keys), 1)

    def test_idle_from_another_backend_keeps_the_theme_fallback(self):
        from dataclasses import replace

        from pixelpet.hermes_display import hermes_sprite

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            daemon.config = replace(daemon.config, theme="hermes-analyst")
            rendered = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="codex"))
            self.assertEqual(self.sprite_bytes(rendered.path),
                             self.sprite_bytes(hermes_sprite("analyst", Status.IDLE, daemon.config.assets_dir)))
            self.assertNotEqual(self.sprite_bytes(rendered.path),
                                self.sprite_bytes(hermes_sprite("hermes", Status.IDLE, daemon.config.assets_dir)))

    def test_idle_between_active_roles_never_reuses_role_art(self):
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root), size=(64, 16))
            daemon.config = replace(daemon.config, theme="hermes-analyst")
            girl = self.idle_reference(Path(root), (64, 16))
            analyst = daemon.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            idle = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes"))
            engineer = daemon.render(StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"))
            done = daemon.render(StatusSnapshot(Status.DONE, "x", title="engineer", backend="hermes"))
            idle_again = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="engineer", backend="hermes"))
            self.assertEqual(self.sprite_bytes(idle.path, (64, 16)), girl)
            self.assertEqual(self.sprite_bytes(idle_again.path, (64, 16)), girl)
            self.assertEqual(idle.key, idle_again.key)
            # Active and completion states keep their own agent artwork.
            for rendered in (analyst, engineer, done):
                self.assertNotEqual(self.sprite_bytes(rendered.path, (64, 16)), girl)
            self.assertEqual(len({analyst.key, idle.key, engineer.key, done.key}), 4)

    def test_idle_countdown_keeps_the_logo_girl_and_only_moves_the_text(self):
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            daemon.config = replace(daemon.config, theme="hermes-analyst")
            girl = self.idle_reference(Path(root))
            first = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes"))
            self.assertIn("H 1H00M / W 2H00M", first.message)
            self.assertEqual(self.sprite_bytes(first.path), girl)
            daemon.limit_reader.current_status.return_value.rate_limits = RateLimits("5H", 100, 81, 59, 119)
            second = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes"))
            self.assertIn("H 59M / W 1H59M", second.message)
            self.assertNotEqual(second.key, first.key)
            self.assertEqual(self.sprite_bytes(second.path), girl)

    def test_last_selected_agent_and_cached_role_idle_art_cannot_survive(self):
        from dataclasses import replace

        from pixelpet.hermes_display import hermes_sprite

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            analyst_art = self.sprite_bytes(hermes_sprite("analyst", Status.IDLE, daemon.config.assets_dir))
            bills_art = self.sprite_bytes(hermes_sprite("bills", Status.IDLE, daemon.config.assets_dir))
            girl = self.sprite_bytes(hermes_sprite("hermes", Status.IDLE, daemon.config.assets_dir))
            daemon.config = replace(daemon.config, theme="hermes-analyst")
            daemon.current_snapshot = StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes")
            first = daemon.render(daemon.current_snapshot)
            daemon.current_rendered = first
            daemon.config = replace(daemon.config, theme="hermes-bills")
            second = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="bills", backend="hermes"))
            self.assertEqual(first.key, second.key)
            self.assertEqual(self.sprite_bytes(first.path), girl)
            self.assertEqual(self.sprite_bytes(second.path), girl)
            self.assertNotEqual(girl, analyst_art)
            self.assertNotEqual(girl, bills_art)

    def test_reconnect_and_reconfigure_rehydrate_the_logo_girl(self):
        import asyncio
        from dataclasses import replace
        from unittest.mock import AsyncMock, Mock

        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root), size=(64, 16))
            daemon.display = Mock(size=(64, 16), disconnect=AsyncMock())
            girl = self.idle_reference(Path(root), (64, 16))
            analyst = daemon.render(StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes"))
            daemon.current_snapshot = StatusSnapshot(Status.WORKING, "x", title="analyst", backend="hermes")
            daemon.current_rendered = analyst
            daemon.last_render_key = analyst.key
            asyncio.run(daemon.drop_connection())
            self.assertIsNone(daemon.current_rendered)
            idle = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="analyst", backend="hermes"))
            self.assertEqual(self.sprite_bytes(idle.path, (64, 16)), girl)
            self.assertNotEqual(idle.key, analyst.key)
            # Switching role theme while idle keeps the same idle frame.
            daemon.config = replace(daemon.config, theme="hermes-engineer")
            asyncio.run(daemon.reconfigure(daemon.config, daemon.pet, connect=False))
            self.assertIsNone(daemon.current_rendered)
            again = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="engineer", backend="hermes"))
            self.assertEqual(again.key, idle.key)
            self.assertEqual(self.sprite_bytes(again.path, (64, 16)), girl)

    def test_unknown_error_and_other_backend_fallbacks(self):
        with tempfile.TemporaryDirectory() as root:
            daemon = self.daemon(Path(root))
            hermes_working = self.sprite_bytes(daemon.render(
                StatusSnapshot(Status.WORKING, "x", title="Hermes", backend="hermes")).path)
            unknown_working = self.sprite_bytes(daemon.render(
                StatusSnapshot(Status.WORKING, "x", title="unconfigured-profile", backend="hermes")).path)
            self.assertEqual(unknown_working, hermes_working)
            # A non-Hermes backend keeps the selected theme's fallback artwork.
            codex = self.sprite_bytes(daemon.render(
                StatusSnapshot(Status.WORKING, "x", title="engineer", backend="codex")).path)
            self.assertEqual(codex, hermes_working)
            # The error state keeps the active agent's own artwork.
            seen = {}
            for role in self.ROLES:
                rendered = daemon.render(StatusSnapshot(Status.FAILED_OFFLINE, "offline", title=role, backend="hermes"))
                digest = self.sprite_bytes(rendered.path)
                self.assertNotIn(digest, seen, f"{role} shares error artwork with {seen.get(digest)}")
                seen[digest] = role

    def test_other_themes_and_devices_never_use_hermes_role_art(self):
        from dataclasses import replace
        from unittest.mock import patch as mock_patch

        from PIL import Image

        with tempfile.TemporaryDirectory() as root, \
                mock_patch("pixelpet.daemon.hermes_sprite", side_effect=AssertionError("Hermes role artwork used")):
            for theme, size in (("bars", (32, 32)), ("radar", (32, 32)), ("radar", (64, 16)),
                                ("terminal", (32, 32)), ("terminal", (64, 16))):
                with self.subTest(theme=theme, size=size):
                    daemon = self.daemon(Path(root), size=size)
                    daemon.config = replace(daemon.config, theme=theme)
                    # Hermes quota reads stay local and deterministic.
                    daemon.hermes_limit_reader = daemon.limit_reader
                    rendered = daemon.render(StatusSnapshot(Status.WORKING, "x", title="engineer", backend="hermes"))
                    with Image.open(rendered.path) as gif:
                        self.assertEqual(gif.size, size)

    @staticmethod
    def asset_sprite(path: Path) -> bytes:
        """The sprite region of a 32x32 source asset, untouched by the panel overlays."""
        from PIL import Image

        with Image.open(path) as gif:
            return gif.convert("RGB").crop((10, 10, 32, 32)).tobytes()

    @staticmethod
    def sprite_mask(path: Path, size=(32, 32)) -> set[tuple[int, int]]:
        from PIL import Image

        with Image.open(path) as gif:
            frame = gif.convert("RGB")
        if size == (64, 16):
            frame = frame.crop((10, 10, 32, 32)).resize((16, 16), Image.Resampling.NEAREST)
        else:
            frame = frame.crop((10, 10, 32, 32))
        width, height = frame.size
        pixels = frame.load()
        return {(x, y) for y in range(height) for x in range(width) if sum(pixels[x, y]) > 90}


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def now(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class SequenceReader:
    """Deterministic stand-in for a state reader: one snapshot per poll."""

    def __init__(self, snapshots) -> None:
        self.snapshots = list(snapshots)
        self.index = 0

    def current_status(self):
        snapshot = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        self.index += 1
        return snapshot


class RecordingDisplay:
    def __init__(self, size=(32, 32)) -> None:
        self.size = size
        self.paths: list[Path] = []
        self.images: list[Path] = []

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def show_gif(self, path) -> None:
        self.paths.append(Path(path))

    async def show_image(self, path) -> None:
        self.images.append(Path(path))


if __name__ == "__main__":
    unittest.main()
