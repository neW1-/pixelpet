"""Fail-closed provider selection and passive local llama.cpp timing telemetry."""
from __future__ import annotations

import math
import os
import re
import stat
from pathlib import Path

from .assistant_state import StatusSnapshot

LOCAL_TIMING_LOG = Path.home() / ".hermes/runtimes/gemma-64k/server-e4b.log"
MAX_TAIL_BYTES = 256 * 1024
MAX_LINES = 1000
_TIMING = re.compile(
    r"^(\d{1,2})\.(\d{2})\.(\d{3})\.(\d{3}) I slot print_timing: id \d+ \| task \d+ \|"
    r"\s+eval time = ([0-9]+(?:\.[0-9]+)?) ms / ([0-9]+) tokens "
    r"\(\s*([0-9]+(?:\.[0-9]+)?) ms per token, ([0-9]+(?:\.[0-9]+)?) tokens per second\)$"
)
_TIMING_MARKER = "slot print_timing:"
_last_source_fingerprint: dict[str, tuple[int, int, int]] = {}
_pending_fresh_start: dict[str, tuple[int, int] | None] = {}


def metric_for_snapshot(snapshot: StatusSnapshot) -> str:
    """Select only from actual provider evidence linked to this snapshot."""
    provider = (snapshot.provider or "").strip().lower()
    model = (snapshot.metric_model or "").strip().lower()
    if provider == "openai-codex":
        return "codex"
    if provider == "opencode-go":
        return "go"
    if provider == "custom" and model == "gemma-4-e4b-it-artemis-q4_0":
        return "local"
    return "unknown"


def read_timing_log(path: Path = LOCAL_TIMING_LOG) -> tuple[float, str] | None:
    """Read only complete, strictly-whitelisted generation timing lines from a bounded tail."""
    global _last_source_fingerprint
    try:
        before = os.stat(path, follow_symlinks=False)
        key = str(path.absolute())
        fingerprint = (before.st_ino, before.st_size, before.st_mtime_ns)
        previous = _last_source_fingerprint.get(key)
        fresh_start = _pending_fresh_start.get(key)
        if previous is not None and (fingerprint[0] != previous[0] or fingerprint[1] < previous[1]):
            _pending_fresh_start[key] = (fingerprint[0], fingerprint[1])
            _last_source_fingerprint[key] = fingerprint
            return None
        if fresh_start is not None:
            if fingerprint[0] != fresh_start[0] or fingerprint[1] <= fresh_start[1]:
                return None
        _last_source_fingerprint[key] = fingerprint
    except OSError:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return None
            length = min(info.st_size, MAX_TAIL_BYTES)
            os.lseek(fd, info.st_size - length, os.SEEK_SET)
            data = bytearray()
            while len(data) < length:
                chunk = os.read(fd, min(65536, length - len(data)))
                if not chunk:
                    return None
                data.extend(chunk)
            after = os.fstat(fd)
            current = os.stat(path, follow_symlinks=False)
            if (after.st_ino != info.st_ino or after.st_size < info.st_size
                    or current.st_ino != info.st_ino or not stat.S_ISREG(current.st_mode)):
                return None
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None

    fresh_offset = fresh_start[1] if fresh_start is not None else None
    if fresh_offset is not None:
        tail_start = info.st_size - length
        if fresh_offset < tail_start:
            return None
        data = data[fresh_offset - tail_start:]
        _pending_fresh_start.pop(key, None)
    lines = bytes(data).splitlines(keepends=True)
    if len(lines) > MAX_LINES:
        return None
    if length and info.st_size > length and lines:
        lines = lines[1:]  # Ignore the potentially partial first record.
    complete = [line[:-1] for line in lines if line.endswith(b"\n")]
    latest: float | None = None
    for raw in complete:
        try:
            line = raw.decode("ascii")
        except UnicodeDecodeError:
            if _TIMING_MARKER.encode() in raw:
                return None
            continue
        if _TIMING_MARKER not in line or "| prompt eval time" in line:
            continue
        match = _TIMING.fullmatch(line)
        if match is None:
            return None
        clock = tuple(map(int, match.groups()[:4]))
        duration, tokens, ms_per_token, rate = map(float, match.groups()[4:])
        if clock[1] > 59 or clock[2] > 999 or clock[3] > 999:
            return None
        if (not all(math.isfinite(v) for v in (duration, tokens, ms_per_token, rate))
                or not (0 < duration <= 86_400_000 and 0 < tokens <= 10_000_000
                        and 0 < ms_per_token <= 86_400_000 and 0 < rate <= 1_000_000)):
            return None
        latest = rate
    return (latest, "age unknown") if latest is not None else None


def read_local_tokens_per_second() -> tuple[float, str] | None:
    # The bounded tail is cheap to inspect; avoid serving stale cached data
    # across rotation/truncation of the source file.
    return read_timing_log()
