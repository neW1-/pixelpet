from __future__ import annotations

import json
import os
import socket
import sqlite3
import time
from dataclasses import replace
from contextlib import closing
from pathlib import Path

from .assistant_state import StatusSnapshot
from .hermes_roles import DEFAULT_ROLE, canonical_hermes_role, hermes_profile_name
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


def latest_session(home: Path) -> tuple[float, str, str | None] | None:
    path = home / "state.db"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            activity = "COALESCE(last_activity_at, ended_at, started_at)" if "last_activity_at" in columns else "COALESCE(ended_at, started_at)"
            model = "model" if "model" in columns else "NULL"
            row = db.execute(
                f"SELECT {activity}, id, {model} FROM sessions WHERE message_count > 0 ORDER BY 1 DESC LIMIT 1"
            ).fetchone()
            return row
    except (sqlite3.Error, ValueError):
        return None


def session_evidence(home: Path, identifier: str) -> tuple[str | None, str | None] | None:
    """Use only the exact, still-open session ID from a live work unit.

    Routing keys are reusable, and a task's creator session is not its worker.
    Old schemas without lifecycle evidence cannot establish an active provider.
    """
    if not identifier or identifier.startswith("agent:"):
        return None
    try:
        path = home / "state.db"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            if not {"billing_provider", "model", "ended_at"} <= columns:
                return None
            rows = db.execute(
                "SELECT billing_provider, model, ended_at FROM sessions WHERE id = ?", (identifier,)
            ).fetchall()
            if len(rows) != 1 or rows[0][2] is not None:
                return None
            provider, model, _ = rows[0]
            if not isinstance(provider, str) or not provider.strip() or not isinstance(model, str) or not model.strip():
                return None
            return provider.strip(), model.strip()
    except (sqlite3.Error, ValueError):
        return None


def session_provider(home: Path, identifier: str) -> str | None:
    evidence = session_evidence(home, identifier)
    return evidence[0] if evidence else None


def admitted_worker_session(db: sqlite3.Connection, task_id: str, run_id: int,
                            profile: Path) -> str | None:
    """The native owner-admitted receipt binds this exact run to a session.

    Never open the arbitrary database path in the receipt; only compare it to
    the expected profile database. Older installations without receipts fail closed.
    """
    try:
        rows = db.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND run_id = ? AND kind = 'owner_admitted'",
            (task_id, run_id),
        ).fetchall()
        if len(rows) != 1:
            return None
        receipt = json.loads(rows[0][0])
        if not isinstance(receipt, dict) or receipt.get("db") != str(profile / "state.db"):
            return None
        sid = receipt.get("session_id")
        return sid if isinstance(sid, str) and sid and not sid.startswith("agent:") else None
    except (sqlite3.Error, ValueError, TypeError):
        return None


def session_model(home: Path, identifier: str) -> str | None:
    if not identifier:
        return None
    try:
        path = home / "state.db"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            if "model" not in columns:
                return None
            match = "id = ? OR session_key = ?" if "session_key" in columns else "id = ?"
            args = (identifier, identifier) if "session_key" in columns else (identifier,)
            row = db.execute(
                f"SELECT model FROM sessions WHERE ({match}) AND model IS NOT NULL "
                "ORDER BY started_at DESC LIMIT 1", args
            ).fetchone()
            return row[0] if row else None
    except (sqlite3.Error, ValueError):
        return None


def kanban_work(home: Path, now: float) -> list[StatusSnapshot]:
    """Read live claimed worker runs, which can run outside the gateway process."""
    snapshots = []
    paths = [home / "kanban.db", *sorted((home / "kanban" / "boards").glob("*/kanban.db"))]
    for path in paths:
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                cols = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
                task_id_expr = "t.id" if "id" in cols else "NULL"
                rows = db.execute(
                    f"SELECT t.assignee, t.session_id, t.model_override, r.worker_pid, {task_id_expr}, r.id "
                    "FROM tasks t JOIN task_runs r ON r.id = t.current_run_id "
                    "WHERE t.status = 'running' AND r.ended_at IS NULL AND r.worker_pid > 0 "
                    "AND t.assignee IS NOT NULL"
                ).fetchall()
                bound_rows = []
                for role, session_id, override, pid, task_id, run_id in rows:
                    profile_role = canonical_hermes_role(role)
                    profile = home if profile_role == DEFAULT_ROLE else home / "profiles" / profile_role
                    worker_id = admitted_worker_session(db, task_id, run_id, profile) if task_id else None
                    bound_rows.append((role, session_id, override, pid, worker_id))
        except (sqlite3.Error, ValueError):
            continue
        for role, session_id, override, pid, worker_id in bound_rows:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            except PermissionError:
                pass
            role = canonical_hermes_role(role)
            profile = home if role == DEFAULT_ROLE else home / "profiles" / role
            evidence = session_evidence(profile, worker_id or "")
            provider, observed_model = evidence or (None, None)
            # Task overrides describe configured model, not actual metric evidence.
            model = (observed_model or session_model(profile, worker_id or "") or session_model(profile, session_id or "")
                     or session_model(home, session_id or "") or override)
            name = hermes_profile_name(role)
            snapshots.append(StatusSnapshot(Status.WORKING, f"{name}: kanban", title=name,
                                            thread_id=session_id, activity=f"{name} kanban",
                                            updated_at_ms=int(now * 1000), backend="hermes", model=model,
                                            provider=provider, metric_model=observed_model))
    return snapshots


class HermesStateReader:
    def __init__(self, home: Path, done_timeout_seconds: float = 30) -> None:
        self.home = home.expanduser().absolute()
        self.done_timeout_seconds = done_timeout_seconds
        self._previous_active: StatusSnapshot | None = None
        self._finished_at: float | None = None

    def current_status(self) -> StatusSnapshot:
        now = time.time()
        homes = [self.home, *sorted((self.home / "profiles").glob("*"))]
        active = []
        last = None
        default_model = None
        for home in homes:
            profile = "Hermes" if home == self.home else home.name
            session = latest_session(home)
            if home == self.home and session:
                default_model = session[2]
            for unit in gateway_work(home):
                if not isinstance(unit, dict):
                    continue
                route = unit.get("route") or unit.get("session_key") or unit.get("session") or ""
                parts = str(route).split(":")
                profile_home = unit.get("profile_home")
                fallback = Path(profile_home).name if profile_home and Path(profile_home) != self.home else profile
                name = unit.get("profile") or (parts[1] if len(parts) > 2 and parts[0] == "agent" else fallback)
                name = hermes_profile_name(name)
                kind = str(unit.get("kind") or "working")
                activity = str(unit.get("current_tool") or ("thinking" if kind == "chat" else kind))
                waiting = bool(unit.get("waiting_for_user"))
                status = Status.NEEDS_INPUT if waiting else Status.WORKING
                if waiting:
                    activity = "waiting"
                live_model = unit.get("model")
                live_provider = unit.get("billing_provider") or unit.get("provider")
                metric_model = None
                # Route identifiers can be reused after a run ends; only an explicit
                # gateway session id proves that persisted evidence is current.
                identifier = str(unit.get("session") or "")
                # Chat active-work uses the routing key, not an actual ID. Managed
                # and session units name their live session ID; explicit session_id
                # is also supported. Never resolve a route into quota evidence.
                live_id = unit.get("session_id") or (identifier if kind in ("managed", "session") else "")
                live_id = live_id if isinstance(live_id, str) and not live_id.startswith("agent:") else ""
                profile_path = self.home if name == "Hermes" else self.home / "profiles" / name
                if live_model and live_provider:
                    model, provider = str(live_model), str(live_provider)
                    metric_model = str(live_model)
                elif live_model or live_provider:
                    # Partial live evidence cannot be completed from persisted/configured values.
                    model, provider = (str(live_model) if live_model else None), None
                else:
                    evidence = session_evidence(profile_path, live_id)
                    provider, model = evidence or (None, None)
                    metric_model = model
                if model is None:
                    # Display-only fallback; metric selection remains unknown without paired evidence.
                    model = session_model(profile_path, identifier) or session_model(home, identifier)
                active.append(StatusSnapshot(status, f"{name}: {activity}", title=name,
                                             activity=f"{name} {activity}", updated_at_ms=int(now * 1000),
                                             backend="hermes", model=str(model) if model else None,
                                             provider=str(provider) if provider else None,
                                             metric_model=metric_model))
            if session and (last is None or session[0] > last[0]):
                last = (*session, profile)
        # Prefer gateway telemetry for a profile that already has an identified live model.
        gateway_profiles = {snap.title for snap in active if snap.model}
        active.extend(snap for snap in kanban_work(self.home, now) if snap.title not in gateway_profiles)
        if active:
            # All concurrent agents get a turn, with waiting agents taking precedence.
            unique = {}
            for snap in active:
                previous = unique.get(snap.title)
                if previous is None or (snap.status == Status.NEEDS_INPUT, bool(snap.model)) > (
                    previous.status == Status.NEEDS_INPUT, bool(previous.model)
                ):
                    unique[snap.title] = snap
            waiting = [snap for snap in unique.values() if snap.status == Status.NEEDS_INPUT]
            choices = sorted(waiting or unique.values(), key=lambda snap: (snap.title or "", snap.model or ""))
            self._previous_active = choices[int(now // 12) % len(choices)]
            self._finished_at = None
            return self._previous_active
        if self._previous_active is not None:
            if self._finished_at is None:
                self._finished_at = now
            if now - self._finished_at < self.done_timeout_seconds:
                return replace(self._previous_active, status=Status.DONE,
                               reason="Hermes work finished", activity=None,
                               updated_at_ms=int(self._finished_at * 1000))
            self._previous_active = None
        if last:
            timestamp, session_id, model, profile = last
            status = Status.DONE if now - timestamp < self.done_timeout_seconds else Status.IDLE
            return StatusSnapshot(status, f"{profile}: last used", session_id, profile,
                                  int(timestamp * 1000), backend="hermes",
                                  model=default_model if status == Status.IDLE else model)
        return StatusSnapshot(Status.IDLE, "No Hermes activity", backend="hermes", model=default_model)
