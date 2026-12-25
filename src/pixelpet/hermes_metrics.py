"""Fail-closed provider selection and passive local llama.cpp timing telemetry."""
from __future__ import annotations

import hashlib
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .assistant_state import StatusSnapshot

LOCAL_TIMING_LOG = Path.home() / ".hermes/runtimes/gemma-64k/server-e4b.log"
MAX_TAIL_BYTES = 256 * 1024
MAX_LINES = 1000
_TIMING = re.compile(
    r"^(\d{1,6})\.(\d{2})\.(\d{3})\.(\d{3}) I slot print_timing: id\s+\d+ \| task\s+\d+ \|"
    r"\s*eval time =\s*([0-9]+(?:\.[0-9]+)?) ms /\s*([0-9]+) tokens "
    r"\(\s*([0-9]+(?:\.[0-9]+)?) ms per token,\s*([0-9]+(?:\.[0-9]+)?) tokens per second\)$"
)
_GENERATION_MARKER = re.compile(rb"slot print_timing:.*?\|\s*eval time\s*=")


@dataclass(frozen=True)
class _Source:
    identity: tuple[int, int]
    size: int
    mtime_ns: int
    anchor: bytes  # digest of the final bounded bytes, not log content
    boundary: int = 0
    boundary_complete: bool = True


_sources: dict[str, _Source | None] = {}
_ANCHOR_BYTES = 4096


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
    key = str(path.absolute())
    previous = _sources.get(key)
    observed_before = key in _sources
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                _sources[key] = None
                return None
            identity = (info.st_dev, info.st_ino)
            # Detect replacement, shrink, same-size rewrite and truncate/regrow
            # across polls. Compare a bounded digest at the prior EOF when a
            # file grows, rather than trusting its size or event timestamp.
            changed = observed_before and previous is None
            if previous is not None:
                changed = (identity != previous.identity or info.st_size < previous.size
                           or (info.st_size == previous.size and info.st_mtime_ns != previous.mtime_ns))
                if not changed and previous.size:
                    n = min(previous.size, _ANCHOR_BYTES)
                    old_tail = os.pread(fd, n, previous.size - n)
                    changed = len(old_tail) != n or hashlib.sha256(old_tail).digest() != previous.anchor
            length = min(info.st_size, MAX_TAIL_BYTES - _ANCHOR_BYTES)
            tail_start = info.st_size - length
            data = bytearray()
            os.lseek(fd, tail_start, os.SEEK_SET)
            while len(data) < length:
                chunk = os.read(fd, min(65536, length - len(data)))
                if not chunk:
                    _sources[key] = None
                    return None
                data.extend(chunk)
            after = os.fstat(fd)
            current = os.stat(path, follow_symlinks=False)
            if (not stat.S_ISREG(current.st_mode)
                    or (after.st_dev, after.st_ino) != identity
                    or (current.st_dev, current.st_ino) != identity
                    or after.st_size != info.st_size or after.st_mtime_ns != info.st_mtime_ns
                    or current.st_size != info.st_size or current.st_mtime_ns != info.st_mtime_ns):
                # An ordinary append may race our bounded snapshot. Do not
                # publish that inconsistent read, but retain the last verified
                # anchor so the next stable poll can distinguish growth from a
                # replacement. Only quarantine on a detected discontinuity.
                ordinary_growth = (
                    not changed and stat.S_ISREG(current.st_mode)
                    and (after.st_dev, after.st_ino) == identity
                    and (current.st_dev, current.st_ino) == identity
                    and after.st_size >= info.st_size and current.st_size >= info.st_size
                    and max(after.st_size, current.st_size) > info.st_size
                )
                if not ordinary_growth:
                    _sources[key] = None
                return None
        finally:
            os.close(fd)
    except (OSError, ValueError):
        _sources[key] = None
        return None

    # Retain this boundary for the entire verified file generation. In
    # particular, unrelated, malformed or partial appends cannot clear it and
    # cause a subsequent poll to resurrect a pre-replacement record.
    boundary = info.st_size if changed else (previous.boundary if previous else 0)
    boundary_complete = (not info.st_size or data.endswith(b"\n")) if changed else (
        previous.boundary_complete if previous else True)
    _sources[key] = _Source(identity, info.st_size, info.st_mtime_ns,
                            hashlib.sha256(data[-_ANCHOR_BYTES:]).digest(),
                            boundary, boundary_complete)
    if changed:
        return None
    scan_start = max(tail_start, boundary)
    data = data[scan_start - tail_start:]
    lines = bytes(data).splitlines(keepends=True)
    if lines and ((scan_start == tail_start and tail_start > boundary)
                  or (scan_start == boundary and not boundary_complete)):
        lines = lines[1:]  # Ignore a potentially partial first record.
    # Retain only the newest bounded complete records; ordinary llama.cpp logs
    # include prompt, total, graph and speculative timing lines as well.
    complete = [line[:-1] for line in lines[-MAX_LINES:] if line.endswith(b"\n")]
    latest: float | None = None
    for raw in complete:
        if not _GENERATION_MARKER.search(raw):
            continue
        try:
            line = raw.decode("ascii")
        except UnicodeDecodeError:
            latest = None
            continue
        match = _TIMING.fullmatch(line) if len(line) <= 512 else None
        if match is None:
            latest = None
            continue
        clock = tuple(map(int, match.groups()[:4]))
        duration, tokens, ms_per_token, rate = map(float, match.groups()[4:])
        if clock[1] > 59 or clock[2] > 999 or clock[3] > 999:
            latest = None
            continue
        if (not all(math.isfinite(v) for v in (duration, tokens, ms_per_token, rate))
                or not (0 < duration <= 86_400_000 and 0 < tokens <= 10_000_000
                        and 0 < ms_per_token <= 86_400_000 and 0 < rate <= 1_000_000)):
            latest = None
            continue
        latest = rate
    return (latest, "age unknown") if latest is not None else None


def read_local_tokens_per_second() -> tuple[float, str] | None:
    # The bounded tail is cheap to inspect; avoid serving stale cached data
    # across rotation/truncation of the source file.
    return read_timing_log()
