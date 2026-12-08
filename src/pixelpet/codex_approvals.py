from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

LOG_NAME = re.compile(r"codex-desktop-([a-f0-9-]+)-(\d+)-t\d+-i\d+-\d+-\d+\.log")
APPROVAL_RECEIVED = re.compile(
    rb"^([^ ]+) info \[electron-message-handler\] \[desktop-notifications\]"
    rb" received approval conversationId=(\S+) kind=(\w+) .*\brequestId=(\S+)"
)
APPROVAL_ANSWERED = re.compile(
    rb"^([^ ]+) info \[host-app-server-manager\] Sending server response"
    rb" id=(\S+) method=item/(\w+)/requestApproval(?:\s|$)"
)
APPROVAL_REASONS = {
    "commandExecution": "Codex is waiting for approval to run a command.",
    "fileChange": "Codex is waiting for approval to change files.",
    "permissions": "Codex is waiting for permissions.",
}


@dataclass(frozen=True)
class ApprovalEvent:
    timestamp_ms: int
    thread_id: str | None
    reason: str


@dataclass
class ApprovalLog:
    inode: int
    offset: int = 0
    events: dict[tuple[bytes, bytes], ApprovalEvent] = field(default_factory=dict)

    def read_new_lines(self, path: Path) -> None:
        with path.open("rb") as handle:
            handle.seek(self.offset)
            for line in handle:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                if match := APPROVAL_RECEIVED.match(line):
                    timestamp, thread_id, kind, request_id = match.groups()
                    self.record(timestamp, kind, request_id, thread_id.decode(errors="replace"))
                elif match := APPROVAL_ANSWERED.match(line):
                    timestamp, request_id, kind = match.groups()
                    self.record(timestamp, kind, request_id, None)

    def record(
        self, timestamp: bytes, kind: bytes, request_id: bytes, thread_id: str | None
    ) -> None:
        reason = APPROVAL_REASONS.get(kind.decode())
        if reason is None:
            return
        try:
            timestamp_ms = int(datetime.fromisoformat(timestamp.decode()).timestamp() * 1000)
        except ValueError:
            return
        self.events[kind, request_id] = ApprovalEvent(timestamp_ms, thread_id, reason)


class CodexApprovalReader:
    def __init__(self, logs_dir: Path) -> None:
        self.logs_dir = logs_dir
        self._logs: dict[Path, ApprovalLog] = {}

    def pending(self) -> dict[str, ApprovalEvent] | None:
        # None keeps rollout-based detection available on installs without Desktop logs.
        logs: dict[Path, ApprovalLog] = {}
        merged: dict[tuple[str, bytes, bytes], tuple[ApprovalEvent, int]] = {}
        for path in self.logs_dir.glob("*/*/*/codex-desktop-*.log"):
            match = LOG_NAME.fullmatch(path.name)
            if not match:
                continue
            instance, pid = match.groups()
            try:
                stat = path.stat()
                log = self._logs.get(path)
                if log is None or log.inode != stat.st_ino or stat.st_size < log.offset:
                    log = ApprovalLog(stat.st_ino)
                if stat.st_size > log.offset:
                    log.read_new_lines(path)
            except OSError:
                continue
            logs[path] = log

            # Requests and responses can be logged by different Desktop processes.
            for (kind, request_id), event in log.events.items():
                key = instance, kind, request_id
                previous = merged.get(key)
                if previous is None or event_order(event) >= event_order(previous[0]):
                    merged[key] = (event, int(pid))

        self._logs = logs
        if not logs:
            return None

        running: dict[int, bool] = {}
        pending: dict[str, ApprovalEvent] = {}
        for event, pid in merged.values():
            if event.thread_id is None:
                continue
            if pid not in running:
                running[pid] = process_is_running(pid)
            if not running[pid]:
                continue
            previous = pending.get(event.thread_id)
            if previous is None or event.timestamp_ms > previous.timestamp_ms:
                pending[event.thread_id] = event
        return pending


def event_order(event: ApprovalEvent) -> tuple[int, bool]:
    # When timestamps tie, an answered request wins.
    return event.timestamp_ms, event.thread_id is None


def process_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True
