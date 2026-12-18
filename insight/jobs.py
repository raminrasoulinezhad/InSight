# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The one browser-fetch slot: whether it is running, and how far along it is.

Every job that drives SEDI's browser shares it, so there is one progress bar and
never two browsers on one profile. `GET /api/refresh/status` serves `job`.
"""

from __future__ import annotations

import threading
from typing import Any

lock = threading.Lock()

# done/total/label drive the progress bar. total==0 means "no countable work yet"
# (starting up, discovering, or a cache-only run), and the UI shows an
# indeterminate bar rather than a misleading 0%.
job: dict[str, Any] = {
    "running": False,
    "message": "",
    "finished": False,
    "ok": False,
    "date": None,
    "done": 0,
    "total": 0,
    "label": "",
    # Which source a combined fetch is on, e.g. "SEDI: ". Shown before the
    # count, so "Fetching 3 of 107" says whose 107 it is.
    "phase": "",
    # One row per Fetch all stage, so the page can show all four at once.
    # Empty for a single-source job, which keeps the one progress bar.
    "phases": [],
}


PHASE_BY_PREFIX = {
    "SEDI: ": "SEDI",
    "SEC EDGAR: ": "SEC EDGAR",
    "Followed insiders: ": "Followed insiders",
}


def snapshot() -> dict[str, Any]:
    """The job as it stands, safe to serialise while it goes on."""
    with lock:
        return {**job, "phases": [dict(p) for p in job.get("phases") or []]}


def take(message: str) -> bool:
    """Claim the slot for a new job. False when one is running."""
    with lock:
        if job["running"]:
            return False
        job.update(
            running=True,
            finished=False,
            ok=False,
            warn=False,
            attention=False,
            phase="",
            message=message,
            date=None,
            # without this the new run inherits the last one's bar and opens at
            # 100%
            done=0,
            total=0,
            label="",
            phases=[],
        )
        return True


def phase_row(name: str) -> dict[str, Any] | None:
    """Caller holds `lock`."""
    rows: list[dict[str, Any]] = job.get("phases") or []
    return next((row for row in rows if row.get("name") == name), None)


def begin_fetch_phases() -> None:
    """Three rows, SEDI already at work."""
    with lock:
        job["phases"] = [
            {
                "name": "SEDI",
                "state": "running",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "opening the browser",
            },
            {
                "name": "SEC EDGAR",
                "state": "waiting",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "",
            },
            {
                "name": "Followed insiders",
                "state": "waiting",
                "done": 0,
                "total": 0,
                "label": "",
                "detail": "",
            },
        ]


def mark_phase_running(name: str, done: int, total: int, label: str) -> None:
    """Caller holds `lock`. A finished row stays finished."""
    row = phase_row(name)
    if row is None or row["state"] in ("done", "failed", "skipped"):
        return
    row.update(state="running", done=done, total=total, label=label)
    if label:
        row["detail"] = ""


def phase_counts(out: dict[str, Any]) -> str:
    parts: list[str] = []
    for key, word in (
        ("fetched", "fetched"),
        ("cached", "already up to date"),
        ("failed", "failed"),
    ):
        n = int(out.get(key) or 0)
        if n:
            parts.append(f"{n} {word}")
    return ", ".join(parts)


def finish_phase(name: str, out: dict[str, Any], n: int) -> None:
    """Record how a Fetch all stage ended, for its own row."""
    with lock:
        row = phase_row(name)
        if row is None:
            return
        err = str(out.get("error") or "")
        if err.startswith("skipped"):
            row.update(state="skipped", label="", detail="no SEC contact configured")
            return
        if err or out.get("stopped"):
            row.update(
                state="failed",
                label="",
                detail=err or str(out.get("stopped") or "failed"),
            )
            return
        detail = phase_counts(out)
        accounted = int(out.get("fetched") or 0) + int(out.get("cached") or 0)
        failed = int(out.get("failed") or 0)
        state = "failed" if failed and not accounted else "done"
        total = max(n, accounted, int(row.get("total") or 0))
        if state == "done":
            row.update(state=state, done=total, total=total, label="", detail=detail)
        else:
            row.update(state=state, label="", detail=detail)


def sedi_notice(message: str) -> None:
    """SEDI's scraper asking for the user (or saying it no longer needs them).
    Shown in place of the progress line, flagged so the page makes it stand out:
    a bot check waiting on a person used to read as "Fetching 1 of 190"."""
    with lock:
        job["attention"] = bool(message)
        show_message(message or "SEDI: check cleared, continuing…")
        row = phase_row("SEDI")
        if row is not None and row["state"] == "running":
            row["detail"] = message or "check cleared, continuing"


def progress(done: int, total: int, label: str) -> None:
    """Publish scrape progress for /api/refresh/status."""
    with lock:
        job.update(done=done, total=total, label=label, attention=False)
        if total:
            where = f" — {label}" if label else ""
            phase = job.get("phase") or ""
            show_message(f"{phase}Fetching {min(done + 1, total)} of {total}{where}")
            name = PHASE_BY_PREFIX.get(str(phase))
            if name:
                mark_phase_running(name, done, total, label)


def show_message(message: str) -> None:
    """Caller holds `lock`."""
    job["message"] = message


def set_phase(phase: str, message: str) -> None:
    with lock:
        job.update(phase=phase, done=0, total=0, label="", attention=False)
        show_message(message)
        name = PHASE_BY_PREFIX.get(phase)
        row = phase_row(name) if name else None
        if row is not None and row["state"] == "waiting":
            row.update(state="running", detail=message)
