from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
import urllib.request
from dataclasses import replace

from .assistant_state import RateLimits, StatusSnapshot
from .codex_rate_limits import LimitSample, LimitWindow
from .codex_state import as_dict, parse_time_ms
from .status import Status

OPENCODE_GO_PROVIDER = "opencode-go"  # OpenCode's own id for its Go inference plan.
GO_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
GO_LOCAL_LIMITS_PATH = "/api/experimental/usage/limits"


class OpencodeGoRateLimitReader:
    """Read the account-wide OpenCode Go usage meters, throttled to one fetch per minute."""

    def __init__(self) -> None:
        self._sample: LimitSample | None = None
        self._next_fetch = 0.0

    def current_status(self) -> StatusSnapshot:
        now = time.monotonic()
        if now >= self._next_fetch:
            self._next_fetch = now + 60
            sample = self._fetch_sample()
            if sample is not None:
                self._sample = sample
        limits = replace(RateLimits() if self._sample is None else self._sample.display(time.time()), show_used=True)
        return StatusSnapshot(Status.IDLE, limits.summary(), backend=OPENCODE_GO_PROVIDER, rate_limits=limits)

    def _fetch_sample(self) -> LimitSample | None:
        key = os.environ.get("OPENCODE_GO_API_KEY", "").strip()
        if key:
            sample = fetch_account_usage(key)
            if sample is not None:
                return sample
        return fetch_local_usage()


def fetch_account_usage(api_key: str) -> LimitSample | None:
    request = urllib.request.Request(
        GO_USAGE_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            # The Go endpoint answers 403 to urllib's default User-Agent.
            "User-Agent": "PixelPet/1.0 (https://github.com/neW1-/pixelpet)",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return parse_usage(json.loads(response.read().decode("utf-8")))
    except Exception:
        return None  # Best effort: the reader keeps the last good sample.


def fetch_local_usage() -> LimitSample | None:
    command = shutil.which("opencode")
    if command is None:
        return None
    try:
        result = subprocess.run(
            [command, "api", "GET", GO_LOCAL_LIMITS_PATH],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        return parse_usage(json.loads(result.stdout))
    except Exception:
        return None  # Best effort: the reader keeps the last good sample.


def parse_usage(data: object) -> LimitSample | None:
    """Read the OpenCode Go usage meters from an account API or local server payload."""
    root = as_dict(data)
    meters = as_dict(root.get("usage"))
    if not meters:
        meters = as_dict(as_dict(root.get("data")).get("go"))
    short = parse_window(meters.get("rolling"), 300)
    weekly = parse_window(meters.get("weekly"), 10080)
    if short is None and weekly is None:
        return None  # The monthly meter has no slot in the shared display model.
    return LimitSample(int(time.time() * 1000), short, weekly)


def parse_window(value: object, minutes: int) -> LimitWindow | None:
    data = as_dict(value)
    used = data.get("percent")
    if type(used) not in (int, float) or not math.isfinite(used) or not 0 <= used <= 100:
        return None
    resets_ms = parse_time_ms(data.get("resetsAt"))
    return LimitWindow(float(used), minutes, resets_ms / 1000 if resets_ms else None)
