from __future__ import annotations

import json
import socket
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .assistant_state import StatusSnapshot
from .status import Status


def gateway_work(home: Path) -> list[dict]:
    """Read live work through the Hermes gateway's local control socket."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1.5)
            client.connect(str(home / "gateway.sock"))
            client.sendall(b'{"verb":"active-work","id":1,"protocol":1}\n')
            with client.makefile("rb") as stream:
                reply = json.loads(stream.readline(2_000_000))
        if isinstance(reply, dict) and reply.get("ok"):
            work = reply["result"]["active_work"]
            if isinstance(work, list):
                return work
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return []


def latest_session(home: Path) -> tuple[float, str] | None:
    path = home / "state.db"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            activity = "COALESCE(last_activity_at, ended_at, started_at)" if "last_activity_at" in columns else "COALESCE(ended_at, started_at)"
            row = db.execute(
                f"SELECT {activity}, id FROM sessions WHERE message_count > 0 ORDER BY 1 DESC LIMIT 1"
            ).fetchone()
            return row
    except (sqlite3.Error, ValueError):
        return None


class HermesStateReader:
    def __init__(self, home: Path, done_timeout_seconds: float = 30) -> None:
        self.home = home.expanduser().absolute()
        self.done_timeout_seconds = done_timeout_seconds

    def current_status(self) -> StatusSnapshot:
        now = time.time()
        homes = [self.home, *sorted((self.home / "profiles").glob("*"))]
        active = []
        last = None
        for home in homes:
            profile = "Hermes" if home == self.home else home.name
            for unit in gateway_work(home):
                if not isinstance(unit, dict):
                    continue
                route = unit.get("route") or unit.get("session_key") or unit.get("session") or ""
                parts = str(route).split(":")
                profile_home = unit.get("profile_home")
                fallback = Path(profile_home).name if profile_home and Path(profile_home) != self.home else profile
                name = unit.get("profile") or (parts[1] if len(parts) > 2 and parts[0] == "agent" else fallback)
                name = "Hermes" if name in ("default", "main") else str(name).rstrip("~")
                kind = str(unit.get("kind") or "working")
                activity = str(unit.get("current_tool") or ("thinking" if kind == "chat" else kind))
                waiting = bool(unit.get("waiting_for_user"))
                status = Status.NEEDS_INPUT if waiting else Status.WORKING
                if waiting:
                    activity = "waiting"
                active.append(StatusSnapshot(status, f"{name}: {activity}", title=name,
                                             activity=f"{name} {activity}", updated_at_ms=int(now * 1000),
                                             backend="hermes"))
            session = latest_session(home)
            if session and (last is None or session[0] > last[0]):
                last = (*session, profile)
        if active:
            return max(active, key=lambda snap: snap.status == Status.NEEDS_INPUT)
        if last:
            timestamp, session_id, profile = last
            status = Status.DONE if now - timestamp < self.done_timeout_seconds else Status.IDLE
            return StatusSnapshot(status, f"{profile}: last used", session_id, profile,
                                  int(timestamp * 1000), backend="hermes")
        return StatusSnapshot(Status.IDLE, "No Hermes activity", backend="hermes")
