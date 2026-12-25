from pathlib import Path
import sqlite3
import tempfile
import unittest

from pixelpet.config import ConfigError, load_config
from pixelpet.hermes_metrics import metric_for_snapshot
from pixelpet.hermes_state import session_provider
from pixelpet.assistant_state import StatusSnapshot
from pixelpet.status import Status


class HermesProviderMetricTest(unittest.TestCase):
    def test_reads_provider_only_from_exact_active_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = sqlite3.connect(Path(tmp) / "state.db")
            db.execute("CREATE TABLE sessions (id TEXT, session_key TEXT, billing_provider TEXT, started_at INTEGER)")
            db.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?)", [
                ("a", "route-a", "openai-codex", 10), ("b", "route-b", "opencode-go", 20),
            ])
            db.commit()
            db.close()
            self.assertEqual(session_provider(Path(tmp), "route-a"), "openai-codex")
            self.assertIsNone(session_provider(Path(tmp), "missing"))

    def test_auto_metric_requires_actual_provider_and_maps_only_supported_values(self):
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="openai-codex")), "codex")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="opencode-go")), "go")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="custom", metric_model="gemma-4-E4B-it-Artemis-Q4_0")), "local")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="custom", model="gemma-4-E4B-it-Artemis-Q4_0")), "unknown")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="custom", model="gemma-3-e4b-it")), "unknown")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", provider="ollama", model="gemma-4-E4B-it-Artemis-Q4_0")), "unknown")
        self.assertEqual(metric_for_snapshot(StatusSnapshot(Status.WORKING, "work", backend="hermes", model="gemma-4-E4B-it-Artemis-Q4_0")), "unknown")

    def test_local_timing_log_whitelists_completed_generation_only(self):
        from pixelpet.hermes_metrics import read_timing_log
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.write_text("0.00.000.000 I slot print_timing: id 0 | task 123 | prompt eval time = 2 ms / 20 tokens (1 ms per token, 20 tokens per second)\n"
                            "0.00.000.000 I slot print_timing: id 0 | task 124 |        eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n")
            self.assertEqual(read_timing_log(path), (35.08, "age unknown"))

    def test_local_timing_log_rejects_bad_file_and_malformed_sample(self):
        from pixelpet.hermes_metrics import read_timing_log
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            path.write_text("0.00.000.000 I slot print_timing: id 0 | task 124 | eval time = nope\n")
            self.assertIsNone(read_timing_log(path))
            path.write_text("0.00.000.000 I slot print_timing: id 0 | task 124 |        eval time = 4218 ms / 149 tokens (28 ms per token, 35 tokens per second)")
            self.assertIsNone(read_timing_log(path))
            link = Path(tmp) / "link.log"
            link.symlink_to(path)
            self.assertIsNone(read_timing_log(link))
            path.unlink()
            self.assertIsNone(read_timing_log(path))

    def test_local_log_rotation_is_rejected_once_then_recovers(self):
        from pixelpet.hermes_metrics import read_timing_log
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.log"
            line = "0.00.000.000 I slot print_timing: id 0 | task 124 |        eval time = 4218.59 ms / 149 tokens ( 28.31 ms per token, 35.08 tokens per second)\n"
            path.write_text(line)
            self.assertEqual(read_timing_log(path), (35.08, "age unknown"))
            replacement = Path(tmp) / "replacement"
            replacement.write_text(line.replace("35.08", "40.00"))
            replacement.replace(path)
            self.assertIsNone(read_timing_log(path))
            self.assertEqual(read_timing_log(path), (40.0, "age unknown"))

    def test_auto_backend_config_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[limits]\nbackend = "auto"\n')
            self.assertEqual(load_config(path).limits_backend, "auto")

    def test_invalid_backend_is_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[limits]\nbackend = "anything"\n')
            with self.assertRaises(ConfigError):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
