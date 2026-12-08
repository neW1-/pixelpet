from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from pixelpet.codex_state import CodexStateReader
from pixelpet.status import Status

NOW_MS = 1_700_000_000_000


class CodexStateReaderTest(unittest.TestCase):
    def test_desktop_approval_beats_recent_work_until_all_requests_are_answered(self) -> None:
        with fixture() as fx:
            waiting = fx.rollout(event("event_msg", {"type": "task_started"}, NOW_MS - 700_000))
            working = fx.rollout(event("event_msg", {"type": "task_started"}, NOW_MS - 5_000))
            fx.thread("waiting", waiting, updated_at_ms=NOW_MS - 700_000, tokens_used=12_000)
            fx.thread("working1", working)
            fx.thread("working2", working)
            requests = fx.desktop_log(os.getpid())
            responses = fx.desktop_log(os.getpid() + 1)
            reader = fx.reader()

            fx.log_approval(requests, "waiting", 42, NOW_MS - 699_000)
            fx.log_approval(requests, "waiting", 43, NOW_MS - 698_000)
            status = reader.current_status(limit=1)
            self.assertEqual(status.status, Status.PERMISSION_REQUIRED)
            self.assertEqual(status.thread_id, "waiting")
            self.assertEqual(status.activity, "NEEDS APPROVAL")
            self.assertEqual(status.usage.value if status.usage else None, 12_000)

            fx.log_answer(responses, 43, "accept", NOW_MS - 2_000)
            self.assertEqual(reader.current_status(limit=1).status, Status.PERMISSION_REQUIRED)

            fx.log_answer(responses, 42, "decline", NOW_MS - 1_000)
            status = reader.current_status(limit=1)
            self.assertEqual(status.status, Status.WORKING)
            self.assertIn(status.thread_id, {"working1", "working2"})

    def test_desktop_approval_clears_after_interrupt_or_new_turn(self) -> None:
        with fixture() as fx:
            started = event("event_msg", {"type": "task_started"}, NOW_MS - 5_000)
            rollout = fx.rollout(started)
            fx.thread("t1", rollout)
            fx.log_approval(fx.desktop_log(os.getpid()), "t1", 42, NOW_MS - 4_000)
            reader = fx.reader()
            self.assertEqual(reader.current_status().status, Status.PERMISSION_REQUIRED)

            aborted = event("event_msg", {"type": "turn_aborted"}, NOW_MS - 3_000)
            with rollout.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(aborted) + "\n")
            self.assertEqual(reader.current_status().status, Status.FAILED_OFFLINE)

            restarted = event("event_msg", {"type": "task_started"}, NOW_MS - 2_000)
            with rollout.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(restarted) + "\n")
            self.assertEqual(reader.current_status().status, Status.WORKING)

    def test_escalated_command_without_desktop_prompt_stays_working(self) -> None:
        with fixture() as fx:
            fx.desktop_log(os.getpid()).touch()
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-1",
                        "name": "exec_command",
                        "arguments": {"cmd": "pwd", "sandbox_permissions": "require_escalated"},
                    },
                    NOW_MS - 3_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()
            self.assertEqual(status.status, Status.WORKING)
            self.assertEqual(status.activity, "RUNNING CMD")

    def test_permission_required_beats_working(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-1",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": "git pull",
                                "sandbox_permissions": "require_escalated",
                                "justification": "Allow network pull?",
                            }
                        ),
                    },
                    NOW_MS - 3_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.PERMISSION_REQUIRED)
            self.assertEqual(status.activity, "NEEDS APPROVAL")
            self.assertIn("Allow network pull", status.reason)

    def test_needs_input_for_request_user_input(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-2",
                        "name": "request_user_input",
                        "arguments": {
                            "questions": [
                                {"question": "Which pet should be active?"}
                            ]
                        },
                    },
                    NOW_MS - 2_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.NEEDS_INPUT)
            self.assertEqual(status.activity, "WAITING INPUT")
            self.assertIn("Which pet", status.reason)

    def test_working_activity_uses_pending_command(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-3",
                        "name": "exec_command",
                        "arguments": {"cmd": ".venv/bin/python -m unittest discover -s tests"},
                    },
                    NOW_MS - 1_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.WORKING)
            self.assertEqual(status.activity, "RUNNING TESTS")

    def test_working_activity_uses_git_command(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-4",
                        "name": "exec_command",
                        "arguments": {"cmd": "git diff --check"},
                    },
                    NOW_MS - 1_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.WORKING)
            self.assertEqual(status.activity, "CHECKING GIT")

    def test_working_activity_uses_patch_tool(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-5",
                        "name": "apply_patch",
                        "arguments": {},
                    },
                    NOW_MS - 1_000,
                ),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.WORKING)
            self.assertEqual(status.activity, "PATCHING")

    def test_done_clears_after_timeout(self) -> None:
        with fixture() as fx:
            recent = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 260_000),
                event("event_msg", {"type": "task_complete"}, NOW_MS - 240_000),
            )
            fx.thread("recent", recent, updated_at_ms=NOW_MS - 240_000)

            self.assertEqual(fx.reader().current_status().status, Status.DONE)

        with fixture() as fx:
            old = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 400_000),
                event("event_msg", {"type": "task_complete"}, NOW_MS - 360_000),
            )
            fx.thread("old", old, updated_at_ms=NOW_MS - 360_000)

            self.assertEqual(fx.reader().current_status().status, Status.IDLE)

    def test_aborted_turn_is_failed(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event("event_msg", {"type": "turn_aborted", "reason": "interrupted"}, NOW_MS - 1_000),
            )
            fx.thread("t1", rollout)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.FAILED_OFFLINE)
            self.assertEqual(status.activity, "FAILED")
            self.assertIn("interrupted", status.reason)

    def test_aborted_turn_does_not_expire(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 400_000),
                event("event_msg", {"type": "turn_aborted", "reason": "interrupted"}, NOW_MS - 360_000),
            )
            fx.thread("old-failed", rollout, updated_at_ms=NOW_MS - 360_000)

            self.assertEqual(fx.reader().current_status().status, Status.FAILED_OFFLINE)

    def test_recent_working_beats_older_failed_thread(self) -> None:
        with fixture() as fx:
            failed = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 400_000),
                event("event_msg", {"type": "turn_aborted", "reason": "interrupted"}, NOW_MS - 360_000),
            )
            working = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
            )
            fx.thread("old-failed", failed, updated_at_ms=NOW_MS - 360_000)
            fx.thread("working", working, updated_at_ms=NOW_MS - 1_000)

            self.assertEqual(fx.reader().current_status().status, Status.WORKING)

    def test_newer_idle_thread_clears_older_failed_thread(self) -> None:
        with fixture() as fx:
            failed = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 400_000),
                event("event_msg", {"type": "turn_aborted", "reason": "interrupted"}, NOW_MS - 360_000),
            )
            idle = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 20_000),
                event("event_msg", {"type": "task_complete"}, NOW_MS - 10_000),
            )
            fx.thread("old-failed", failed, updated_at_ms=NOW_MS - 360_000)
            fx.thread("newer-idle", idle, updated_at_ms=NOW_MS - 10_000)

            status = fx.reader(done_timeout_seconds=0).current_status()

            self.assertEqual(status.status, Status.IDLE)
            self.assertEqual(status.thread_id, "newer-idle")

    def test_cli_thread_is_ignored(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event(
                    "response_item",
                    {
                        "type": "function_call",
                        "call_id": "call-cli",
                        "name": "exec_command",
                        "arguments": {"sandbox_permissions": "require_escalated"},
                    },
                    NOW_MS - 2_000,
                )
            )
            fx.thread("cli", rollout, source="cli", thread_source="cli")

            self.assertEqual(fx.reader().current_status().status, Status.IDLE)

    def test_tokens_used_is_extracted_from_thread(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
            )
            fx.thread("t1", rollout, tokens_used=1250000)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.WORKING)
            self.assertIsNotNone(status.usage)
            if status.usage:
                self.assertEqual(status.usage.value, 1250000)
                self.assertEqual(status.usage.display_kind, "tokens")

    def test_tokens_used_missing_column_graceful(self) -> None:
        with fixture() as fx:
            # Create a fixture DB without tokens_used column, insert a row directly
            rollout = fx.rollout(event("event_msg", {"type": "task_started"}, NOW_MS - 5_000))
            connection = sqlite3.connect(fx.db)
            try:
                connection.execute("drop table threads")
                connection.execute(
                    "create table threads ("
                    "id text, rollout_path text, cwd text, title text, "
                    "preview text, source text, thread_source text, agent_nickname text, "
                    "cli_version text, git_branch text, updated_at integer, "
                    "updated_at_ms integer, archived integer)"
                )
                connection.execute(
                    "insert into threads (id, rollout_path, cwd, title, preview, source, "
                    "thread_source, agent_nickname, cli_version, git_branch, updated_at, "
                    "updated_at_ms, archived) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("t1", str(rollout), str(fx.root), "Test thread", "Preview",
                     "vscode", "user", None, "test", "main",
                     (NOW_MS - 5_000) // 1000, NOW_MS - 5_000, 0),
                )
                connection.commit()
            finally:
                connection.close()

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.WORKING)
            self.assertIsNone(status.usage)

    def test_missing_db_is_failed_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reader = CodexStateReader(
                codex_home=Path(tmp),
                state_db_path=Path(tmp) / "missing.sqlite",
                now_ms=lambda: NOW_MS,
            )

            self.assertEqual(reader.current_status().status, Status.FAILED_OFFLINE)

    def test_tokens_used_populates_usage(self) -> None:
        with fixture() as fx:
            rollout = fx.rollout(
                event("event_msg", {"type": "task_started"}, NOW_MS - 5_000),
                event("event_msg", {"type": "task_complete"}, NOW_MS - 3_000),
            )
            fx.thread("t1", rollout, tokens_used=42_000)

            status = fx.reader().current_status()

            self.assertEqual(status.status, Status.DONE)
            self.assertIsNotNone(status.usage)
            assert status.usage is not None
            self.assertEqual(status.usage.value, 42_000)
            self.assertEqual(status.usage.display_kind, "tokens")
            self.assertEqual(status.backend, "codex")


class Fixture:
    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "state_5.sqlite"
        self.logs = self.root / "desktop-logs"
        self._setup_db()

    def __enter__(self) -> "Fixture":
        return self

    def __exit__(self, *args: object) -> None:
        self.tmp.cleanup()

    def _setup_db(self) -> None:
        connection = sqlite3.connect(self.db)
        try:
            connection.execute(
                """
                create table threads (
                  id text,
                  rollout_path text,
                  cwd text,
                  title text,
                  preview text,
                  source text,
                  thread_source text,
                  agent_nickname text,
                  cli_version text,
                  git_branch text,
                  updated_at integer,
                  updated_at_ms integer,
                  tokens_used integer,
                  archived integer
                )
                """
            )
        finally:
            connection.close()

    def rollout(self, *events: dict[str, object]) -> Path:
        path = self.root / f"rollout-{len(list(self.root.glob('rollout-*')))}.jsonl"
        path.write_text("\n".join(json.dumps(item) for item in events) + "\n", encoding="utf-8")
        return path

    def thread(
        self,
        thread_id: str,
        rollout_path: Path,
        source: str = "vscode",
        thread_source: str = "user",
        updated_at_ms: int = NOW_MS - 1_000,
        tokens_used: int | None = None,
    ) -> None:
        connection = sqlite3.connect(self.db)
        try:
            connection.execute(
                """
                insert into threads values (
                  ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    thread_id,
                    str(rollout_path),
                    str(self.root),
                    "Test thread",
                    "Preview",
                    source,
                    thread_source,
                    None,
                    "test",
                    "main",
                    updated_at_ms // 1000,
                    updated_at_ms,
                    tokens_used,
                    0,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def reader(self, done_timeout_seconds: float = 300, active_window_seconds: float = 300) -> CodexStateReader:
        return CodexStateReader(
            codex_home=self.root,
            state_db_path=self.db,
            done_timeout_seconds=done_timeout_seconds,
            active_window_seconds=active_window_seconds,
            now_ms=lambda: NOW_MS,
            desktop_logs_dir=self.logs,
        )

    def desktop_log(self, pid: int) -> Path:
        day = self.logs / "2023" / "11" / "14"
        day.mkdir(parents=True, exist_ok=True)
        return day / f"codex-desktop-abc-{pid}-t0-i1-221320-0.log"

    def log_approval(self, path: Path, thread_id: str, request_id: int, timestamp_ms: int) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{timestamp(timestamp_ms)} info [electron-message-handler] [desktop-notifications]"
                f" received approval conversationId={thread_id} kind=commandExecution "
                f"rendererWindowFocused=true requestId={request_id}\n"
            )

    def log_answer(self, path: Path, request_id: int, decision: str, timestamp_ms: int) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                f"{timestamp(timestamp_ms)} info [host-app-server-manager] Sending server response "
                f"id={request_id} method=item/commandExecution/requestApproval "
                f"response={json.dumps({'decision': decision})}\n"
            )


def fixture() -> Fixture:
    return Fixture()


def event(event_type: str, payload: dict[str, object], timestamp_ms: int) -> dict[str, object]:
    return {"timestamp": timestamp(timestamp_ms), "type": event_type, "payload": payload}


def timestamp(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


if __name__ == "__main__":
    unittest.main()
