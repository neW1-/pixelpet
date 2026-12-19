from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable

from .assistant_state import SessionUsage, StatusSnapshot
from .codex_state import (
    _now_ms, activity_for_command, as_dict, event_time_ms, parse_event, read_jsonl_tail, string_or_none, string_value,
)
from .config import default_claude_home
from .status import Status, status_priority

TOOL_ACTIVITIES = {
    "Read": "READING FILES",
    "Glob": "READING FILES",
    "Grep": "READING FILES",
    "Edit": "PATCHING",
    "Write": "PATCHING",
    "NotebookEdit": "PATCHING",
    "WebSearch": "SEARCHING WEB",
    "WebFetch": "FETCHING WEB",
    "Agent": "SUBAGENT",
    "Task": "SUBAGENT",
    "TodoWrite": "PLANNING",
    "TaskCreate": "PLANNING",
    "TaskUpdate": "PLANNING",
    "AskUserQuestion": "WAITING INPUT",
}


class ClaudeStateReader:
    """Read live Claude Code sessions (terminal and IDE) from its local session registry.

    ``<home>/sessions/<pid>.json`` carries each running session's state. The
    transcript under ``<home>/projects`` adds the title, tool activity and tokens.
    """

    def __init__(
        self,
        claude_home: Path | None = None,
        done_timeout_seconds: float = 300.0,
        now_ms: Callable[[], int] | None = None,
        is_alive: Callable[[int], bool] | None = None,
    ) -> None:
        self.claude_home = (claude_home or default_claude_home()).expanduser()
        self.done_timeout_ms = int(done_timeout_seconds * 1000)
        self._now_ms = now_ms or _now_ms
        self._is_alive = is_alive or process_is_alive
        self._transcripts: dict[str, Path] = {}
        self._tokens: dict[Path, TokenCounter] = {}

    def current_status(self) -> StatusSnapshot:
        if not self.claude_home.is_dir():
            return StatusSnapshot(
                Status.FAILED_OFFLINE, f"Claude home not found: {self.claude_home}", activity="FAILED", backend="claude"
            )
        snapshots = [self._summarize(session) for session in self._read_sessions()]
        if not snapshots:
            return StatusSnapshot(Status.IDLE, "No running Claude Code sessions.", activity="IDLE", backend="claude")
        return max(snapshots, key=claude_status_sort_key)

    def _read_sessions(self) -> list[dict[str, Any]]:
        sessions = []
        for path in (self.claude_home / "sessions").glob("*.json"):
            try:
                session = parse_event(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                continue
            if not session or not string_value(session.get("sessionId")):
                continue
            # Crashed sessions leave their registry file behind.
            pid = session.get("pid")
            if type(pid) is int and pid > 0 and self._is_alive(pid):
                sessions.append(session)
        return sessions

    def _summarize(self, session: dict[str, Any]) -> StatusSnapshot:
        session_id = string_value(session.get("sessionId"))
        transcript = self._transcript(session_id)
        events = [event for event in read_jsonl_tail(transcript) if not event.get("isSidechain")]
        calls = pending_tools(events)
        status, reason, activity = self._classify(session, events, calls)
        status_ms = session.get("statusUpdatedAt")
        updated_ms = max(status_ms if type(status_ms) is int else 0, *(event_time_ms(event) for event in events), 0)
        return StatusSnapshot(
            status,
            reason,
            session_id,
            session_title(session, events),
            updated_ms or None,
            activity,
            usage=self._usage(transcript),
            backend="claude",
        )

    def _classify(
        self, session: dict[str, Any], events: list[dict[str, Any]], calls: list[dict[str, Any]]
    ) -> tuple[Status, str, str]:
        state = string_value(session.get("status"))
        tool = string_value(calls[-1].get("name")) if calls else ""

        if state == "waiting" or (state == "busy" and tool == "AskUserQuestion"):
            waiting_for = string_value(session.get("waitingFor"))
            asks_input = re.search(r"input|question|answer|dialog", waiting_for, re.IGNORECASE)
            if tool == "AskUserQuestion" or (tool != "ExitPlanMode" and asks_input):
                return Status.NEEDS_INPUT, waiting_for or "Claude is waiting for your input.", "WAITING INPUT"
            return Status.PERMISSION_REQUIRED, waiting_for or "Claude is waiting for approval.", "APPROVAL"
        if state == "busy":
            return Status.WORKING, "Claude is working.", activity_for_tool(calls[-1]) if calls else "THINKING"

        last = next((event for event in reversed(events) if event.get("type") in {"user", "assistant"}), None)
        if last is not None and self._now_ms() - event_time_ms(last) <= self.done_timeout_ms:
            if last.get("isApiErrorMessage"):
                return Status.FAILED_OFFLINE, "Claude API error.", "FAILED"
            # An interrupted turn ends with a user event.
            if last["type"] == "assistant":
                return Status.DONE, "Claude finished.", "DONE"
        return Status.IDLE, "No active Claude work.", "IDLE"

    def _transcript(self, session_id: str) -> Path | None:
        path = self._transcripts.get(session_id)
        if path is None or not path.exists():
            # Session IDs are unique, so the project directory name does not matter.
            if not re.fullmatch(r"[\w-]+", session_id):
                return None
            path = next((self.claude_home / "projects").glob(f"*/{session_id}.jsonl"), None)
            if path is not None:
                self._transcripts[session_id] = path
        return path

    def _usage(self, transcript: Path | None) -> SessionUsage | None:
        if transcript is None:
            return None
        tokens = self._tokens.setdefault(transcript, TokenCounter(transcript)).total()
        return SessionUsage(tokens) if tokens else None


class TokenCounter:
    """Sum a transcript's tokens, reading only the bytes added since the last poll."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._offset = 0
        self._by_message: dict[str, int] = {}

    def total(self) -> int:
        try:
            if self.path.stat().st_size < self._offset:
                self._offset = 0
                self._by_message.clear()
            with self.path.open("rb") as handle:
                handle.seek(self._offset)
                for line in handle:
                    if not line.endswith(b"\n"):
                        break
                    self._offset += len(line)
                    if b'"usage"' in line and b'"assistant"' in line:
                        self._add(line)
        except OSError:
            pass
        return sum(self._by_message.values())

    def _add(self, line: bytes) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("type") != "assistant":
            return
        message = as_dict(event.get("message"))
        usage = as_dict(message.get("usage"))
        # One response spans several events that repeat its usage. Cache reads
        # resend the same context on each request, so they are left out.
        counts = (usage.get(key) for key in ("input_tokens", "cache_creation_input_tokens", "output_tokens"))
        self._by_message[string_value(message.get("id"))] = sum(n for n in counts if type(n) is int)


def process_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def message_blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    content = as_dict(event.get("message")).get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def pending_tools(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("type") == "assistant":
            for block in message_blocks(event):
                if block.get("type") == "tool_use":
                    calls[string_value(block.get("id"))] = block
        elif event.get("type") == "user":
            results = [block for block in message_blocks(event) if block.get("type") == "tool_result"]
            if not results and not event.get("isMeta"):
                calls.clear()  # A new prompt, so earlier calls were abandoned.
            for block in results:
                calls.pop(string_value(block.get("tool_use_id")), None)
    return list(calls.values())


def activity_for_tool(call: dict[str, Any]) -> str:
    name = string_value(call.get("name"))
    if name == "Bash":
        command = string_value(as_dict(call.get("input")).get("command"))
        return activity_for_command({"command": re.sub(r"^\s*cd\s+[^;&|]+(?:&&|;)\s*", "", command)})
    return TOOL_ACTIVITIES.get(name, "USING TOOL")


def session_title(session: dict[str, Any], events: list[dict[str, Any]]) -> str | None:
    for event in reversed(events):
        if event.get("type") == "ai-title":
            return string_or_none(event.get("aiTitle"))
    # Derived names only repeat the working directory.
    return None if session.get("nameSource") == "derived" else string_or_none(session.get("name"))


def claude_status_sort_key(snapshot: StatusSnapshot) -> tuple[bool, bool, int, int]:
    return (
        snapshot.status in {Status.PERMISSION_REQUIRED, Status.NEEDS_INPUT},
        snapshot.status != Status.IDLE,
        snapshot.updated_at_ms or 0,
        status_priority(snapshot.status),
    )
