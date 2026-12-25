from pathlib import Path
from dataclasses import replace
import json
from contextlib import closing
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from pixelpet.config import ConfigError, load_config
from pixelpet.hermes_metrics import metric_for_snapshot
from pixelpet.hermes_state import HermesStateReader, kanban_work, session_provider
from pixelpet.assistant_state import RateLimits, StatusSnapshot
from pixelpet.status import Status


class HermesProviderMetricTest(unittest.TestCase):
    def test_reads_provider_only_from_exact_active_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with closing(sqlite3.connect(home / "state.db")) as db, db:
                db.execute("CREATE TABLE sessions (id TEXT, session_key TEXT, billing_provider TEXT, model TEXT, started_at INTEGER, ended_at INTEGER)")
                db.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)", [
                    ("a", "agent:engineer:reused", "openai-codex", "codex", 10, 11),
                    ("b", "agent:engineer:reused", "opencode-go", "glm", 20, None),
                ])
            self.assertIsNone(session_provider(home, "a"))
            self.assertIsNone(session_provider(home, "agent:engineer:reused"))
            self.assertEqual(session_provider(home, "b"), "opencode-go")
            self.assertIsNone(session_provider(home, "missing"))

    def test_auto_metric_requires_actual_provider_and_maps_only_supported_values(self):
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="openai-codex")), "codex")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="opencode-go")), "go")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="custom", metric_model="gemma-4-E4B-it-Artemis-Q4_0")), "local")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="custom", model="gemma-4-E4B-it-Artemis-Q4_0")), "unknown")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", model="gemma-4-E4B-it-Artemis-Q4_0")), "unknown")

    def test_gateway_requires_current_session_and_complete_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            profile = home / "profiles" / "engineer"; profile.mkdir(parents=True)
            with closing(sqlite3.connect(profile / "state.db")) as db, db:
                db.execute("CREATE TABLE sessions (id TEXT, session_key TEXT, billing_provider TEXT, model TEXT, message_count INTEGER, started_at REAL, ended_at REAL)")
                db.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?, 1, ?, ?)", [
                    ("old", "agent:engineer:reused", "openai-codex", "codex-x", 1, 2),
                    ("current", "agent:engineer:reused", "opencode-go", "glm", 3, None),
                ])
            reader = HermesStateReader(home)
            base = {"route":"agent:engineer:reused", "profile":"engineer", "kind":"chat"}
            cases = [({}, "unknown"), ({"session":"agent:engineer:reused"}, "unknown"),
                     ({"session":"old"}, "unknown"), ({"session_id":"old"}, "unknown"),
                     ({"kind":"managed", "session":"old"}, "unknown"),
                     ({"kind":"managed", "session":"current"}, "go"),
                     ({"session_id":"current", "model":"sol"}, "unknown"),
                     ({"session_id":"current"}, "go"),
                     ({"model":"sol", "provider":"openai-codex"}, "codex")]
            for fields, metric in cases:
                with self.subTest(fields=fields), patch("pixelpet.hermes_state.gateway_work", side_effect=lambda p: [{**base, **fields}] if p == home else []):
                    snap = reader.current_status()
                    self.assertEqual(metric_for_snapshot(snap), metric)
                    self.assertEqual(snap.title, "engineer")

    def test_kanban_uses_current_admission_not_creator_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            profile = home / "profiles" / "engineer"; profile.mkdir(parents=True)
            with closing(sqlite3.connect(profile / "state.db")) as db, db:
                db.execute("CREATE TABLE sessions (id TEXT, billing_provider TEXT, model TEXT, started_at REAL, ended_at REAL)")
                db.executemany("INSERT INTO sessions VALUES (?, ?, ?, 1, NULL)", [
                    ("creator", "openai-codex", "sol"), ("worker", "opencode-go", "glm")])
            with closing(sqlite3.connect(home / "kanban.db")) as db, db:
                db.execute("CREATE TABLE tasks (id TEXT, assignee TEXT, session_id TEXT, model_override TEXT, status TEXT, current_run_id INTEGER)")
                db.execute("CREATE TABLE task_runs (id INTEGER, worker_pid INTEGER, ended_at REAL)")
                db.execute("CREATE TABLE task_events (task_id TEXT, run_id INTEGER, kind TEXT, payload TEXT)")
                db.execute("INSERT INTO tasks VALUES ('card', 'engineer', 'creator', 'sol', 'running', 2)")
                db.execute("INSERT INTO task_runs VALUES (2, ?, NULL)", (os.getpid(),))
                receipt = json.dumps({"db":str(profile / "state.db"), "session_id":"worker"})
                db.execute("INSERT INTO task_events VALUES ('card', 1, 'owner_admitted', ?)", (receipt,))
            self.assertEqual(metric_for_snapshot(kanban_work(home, 10)[0]), "unknown")
            with closing(sqlite3.connect(home / "kanban.db")) as db, db:
                db.execute("INSERT INTO task_events VALUES ('card', 2, 'owner_admitted', ?)", (receipt,))
            self.assertEqual(metric_for_snapshot(kanban_work(home, 10)[0]), "go")
            with closing(sqlite3.connect(profile / "state.db")) as db, db:
                db.execute("UPDATE sessions SET ended_at=4 WHERE id='worker'")
            self.assertEqual(metric_for_snapshot(kanban_work(home, 10)[0]), "unknown")

    def test_local_log_rotation_requires_fresh_complete_record_after_multiple_polls(self):
        from pixelpet.hermes_metrics import read_timing_log
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            line = "0.00.000.000 I slot print_timing: id 0 | task 124 |        eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n"
            path.write_text(line)
            self.assertEqual(read_timing_log(path), (35.08, "age unknown"))
            replacement = Path(tmp) / "replacement"; replacement.write_text(line); replacement.replace(path)
            self.assertIsNone(read_timing_log(path))
            self.assertIsNone(read_timing_log(path))
            with path.open("a") as f: f.write("unrelated event\n")
            self.assertIsNone(read_timing_log(path))
            self.assertIsNone(read_timing_log(path))
            with path.open("a") as f: f.write(line.replace("35.08", "40.00")[:-1])
            self.assertIsNone(read_timing_log(path))
            with path.open("a") as f: f.write("\n")
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))
            path.write_text(line)  # same inode, truncated
            self.assertIsNone(read_timing_log(path))
            with path.open("a") as f: f.write("other event\n")
            self.assertIsNone(read_timing_log(path))
            self.assertIsNone(read_timing_log(path))
            with path.open("a") as f: f.write(line.replace("35.08", "41.00"))
            self.assertEqual(read_timing_log(path), (41.0, "age unknown"))

    def test_ordinary_append_race_recovers_on_first_stable_poll(self):
        from pixelpet.hermes_metrics import read_timing_log
        line = "1200.00.000.000 I slot print_timing: id  0 | task 12345 | eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"; path.write_text(line)
            self.assertEqual(read_timing_log(path), (35.08, "age unknown"))
            original_read = os.read
            appended = False
            def race(fd, count):
                nonlocal appended
                if not appended:
                    appended = True
                    with path.open("a") as writer: writer.write(line.replace("35.08", "40.00"))
                return original_read(fd, count)
            with patch("pixelpet.hermes_metrics.os.read", side_effect=race):
                self.assertIsNone(read_timing_log(path))
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))

    def test_real_log_spacing_and_other_timing_labels(self):
        from pixelpet.hermes_metrics import read_timing_log
        line = "1200.00.000.000 I slot print_timing: id  0 | task 12345 |        eval time =    4218.59 ms /   149 tokens (   28.31 ms per token,    35.08 tokens per second)\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.write_text("unrelated\n" * 1200 + line + line.replace("eval time", "prompt eval time").replace("35.08", "80.00") + "1200.00.000.001 I slot print_timing: id  0 | task 12345 | total time = 4218.59 ms\n")
            self.assertEqual(read_timing_log(path), (35.08, "age unknown"))
            with path.open("a") as f: f.write(line.replace("35.08", "40.00"))
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))

    def test_timing_timestamp_fields_are_range_checked(self):
        from pixelpet.hermes_metrics import read_timing_log
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.write_text("0.99.999.999 I slot print_timing: id 0 | task 124 |        eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n")
            self.assertIsNone(read_timing_log(path))

    def test_timing_source_safety_negatives(self):
        from pixelpet.hermes_metrics import read_timing_log
        line = "0.00.000.000 I slot print_timing: id 0 | task 124 |        eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(read_timing_log(root / "missing"))
            valid = root / "valid"; valid.write_text(line)
            link = root / "link"; link.symlink_to(valid)
            self.assertIsNone(read_timing_log(link))
            fifo = root / "fifo"; os.mkfifo(fifo)
            self.assertIsNone(read_timing_log(fifo))
            for label, value in [("prompt", line.replace("eval time", "prompt eval time")),
                                 ("zero", line.replace("35.08", "0.00")),
                                 ("malformed", line.replace("35.08", "bogus")),
                                 ("partial", line[:-1])]:
                path = root / label; path.write_text(value)
                self.assertIsNone(read_timing_log(path), label)
            self.assertEqual(read_timing_log(valid), (35.08, "age unknown"))
            with valid.open("a") as f: f.write(line.replace("35.08", "bogus"))
            self.assertIsNone(read_timing_log(valid))
            with valid.open("a") as f: f.write(line.replace("35.08", "42.00"))
            self.assertEqual(read_timing_log(valid), (42.0, "age unknown"))

    def test_integrated_role_switch_metrics_idle_and_manual_frames(self):
        from PIL import Image, ImageSequence
        from pixelpet.config import RuntimeConfig, MarqueeConfig
        from pixelpet.daemon import PixelPetDaemon
        from pixelpet.pet_pack import load_pet
        from pixelpet.marquee import draw_text_unclipped, measure_text
        from PIL import ImageDraw
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            reader = HermesStateReader(home, 0)
            active = [{"profile":"engineer", "kind":"chat", "model":"glm", "provider":"opencode-go"},
                      {"profile":"writer", "kind":"chat", "model":"gemma-4-E4B-it-Artemis-Q4_0", "provider":"custom"}]
            config = RuntimeConfig(theme="hermes", display_mode="rate_limits", limits_backend="auto", dry_run=True,
                                   marquee=MarqueeConfig(cache_dir=home / "cache"))
            for size in ((32, 32), (64, 16)):
                active[0] = {"profile":"engineer", "kind":"chat", "model":"glm", "provider":"opencode-go"}
                daemon = PixelPetDaemon.from_config(config, load_pet(config.pet_id, config.assets_dir))
                daemon.display = Mock(size=size)
                default, go, codex = Mock(), Mock(), Mock()
                default.current_status.return_value.rate_limits = RateLimits("5H", 10, 20, 60, 120)
                go.current_status.return_value.rate_limits = RateLimits("5H", 100, 0, show_used=True)
                codex.current_status.return_value.rate_limits = RateLimits("5H", 100, 0)
                daemon.limit_reader, daemon.auto_go_limit_reader, daemon.hermes_limit_reader = default, go, codex
                box = (17,10,64,15) if size == (64,16) else (0,27,32,32)
                def lane_frames(render):
                    with Image.open(render.path) as gif:
                        self.assertEqual(gif.size, size)
                        return [frame.convert("RGB").crop(box) for frame in ImageSequence.Iterator(gif)]
                def assert_label(render, label):
                    self.assertIn(label, render.message)
                    frames = lane_frames(render)
                    expected = Image.new("RGB", (box[2]-box[0],5))
                    draw_text_unclipped(ImageDraw.Draw(expected), label, 0, 0, "#bbcede")
                    self.assertEqual(frames[0].tobytes(), expected.tobytes())
                    # Confirm the complete suffix can scroll onto the physical lane,
                    # rather than merely including it in message metadata.
                    offset = max(0, (measure_text(label) - expected.width + 1) // 2 * 2)
                    suffix = Image.new("RGB", expected.size)
                    draw_text_unclipped(ImageDraw.Draw(suffix), label, -offset, 0, "#bbcede")
                    self.assertIn(suffix.tobytes(), [frame.tobytes() for frame in frames])
                with patch("pixelpet.hermes_state.gateway_work", side_effect=lambda p: active if p == home else []), \
                     patch("pixelpet.hermes_state.time.time", return_value=24), \
                     patch("pixelpet.daemon.read_local_tokens_per_second", return_value=(35.08,"age unknown")) as local:
                    snap = reader.current_status()
                    self.assertEqual(snap.title, "engineer")
                    first = daemon.render(snap); assert_label(first, "GO H0 W100 USED")
                    self.assertEqual(daemon.render(snap).key, first.key)
                    go.current_status.assert_called(); codex.current_status.assert_not_called(); default.current_status.assert_not_called(); local.assert_not_called()
                    active[0] = {**active[0], "model":"sol", "provider":"openai-codex"}
                    changed = daemon.render(reader.current_status()); assert_label(changed, "CODEX H100 W0 LEFT")
                    self.assertNotEqual(first.key, changed.key)
                    codex.current_status.return_value.rate_limits = RateLimits()
                    missing = daemon.render(reader.current_status()); assert_label(missing, "CODEX H-- W-- LEFT")
                    self.assertNotEqual(missing.key, changed.key)
                    with patch("pixelpet.hermes_state.time.time", return_value=36):
                        local_snap = reader.current_status()
                        self.assertEqual(local_snap.title, "writer")
                        local_render = daemon.render(local_snap); assert_label(local_render, "LOCAL LAST 35.08 TOK/S")
                        local.return_value = None
                        unavailable = daemon.render(local_snap); assert_label(unavailable, "LOCAL LAST -- TOK/S")
                        self.assertNotEqual(unavailable.key, local_render.key)
                    idle = daemon.render(StatusSnapshot(Status.IDLE, "idle", title="engineer", backend="hermes"))
                    self.assertIn("H 1H00M / W 2H00M", idle.message)
                    default.current_status.assert_called()
                    if size == (64,16):
                        frames=lane_frames(idle); self.assertTrue(all(f.tobytes()==frames[0].tobytes() for f in frames)); self.assertIsNotNone(frames[-1].getbbox())
                    daemon.config = replace(config, limits_backend="hermes_agent")
                    manual = daemon.render(snap); self.assertNotIn("GO H0 W100 USED", manual.message)
                    daemon.config = config
                    self.assertEqual(daemon.render(snap).key, first.key)

    def test_auto_backend_config_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"; path.write_text('[limits]\nbackend = "auto"\n')
            self.assertEqual(load_config(path).limits_backend, "auto")

    def test_invalid_backend_is_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"; path.write_text('[limits]\nbackend = "anything"\n')
            with self.assertRaises(ConfigError): load_config(path)


if __name__ == "__main__": unittest.main()
