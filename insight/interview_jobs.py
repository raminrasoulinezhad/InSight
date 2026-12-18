# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Reading interviews in the background, and filing what they said in the notes.

`interviews.py` reads one video; this module queues them, and answers what the
Interviews tab and the note dialog ask for.
"""

from __future__ import annotations

import threading
from typing import Any

from . import errors, interviews, notes, paths, settings

# Interviews have their own queue, apart from the refresh slot: they need no
# browser, so a link pasted during a Fetch all (or during another interview)
# waits its turn instead of being refused. One worker reads them in order, which
# keeps the free LLM keys' per-minute limits out of reach.
lock = threading.Lock()


jobs: list[dict[str, Any]] = []  # {video_id, url, state: queued|running|failed, message}


worker: threading.Thread | None = None


def queue(url: str, engine: str = "", model: str = "") -> dict[str, Any]:
    """Add a link to the queue, starting the worker if it is idle.

    A video already waiting or being read is not queued twice; a failed one is
    tried again.
    """
    global worker
    vid = interviews.video_id(url)
    # Rebuilt from the id: the pasted text only has to contain one, so as given
    # it could be a javascript: link that the card would then render.
    url = f"https://www.youtube.com/watch?v={vid}"
    with lock:
        for job in jobs:
            if job["video_id"] == vid and job["state"] != "failed":
                return dict(job)
        jobs[:] = [j for j in jobs if j["video_id"] != vid]
        prefs = settings.load_settings(paths.settings_file())
        job = {
            "video_id": vid,
            "url": url,
            "state": "queued",
            "message": "Waiting…",
            "title": "",
            # Chosen when queued, so changing the selector later does not
            # change what a waiting link is read with.
            "engine": engine if engine in settings.ENGINES else prefs["interview_engine"],
            "model": model if model in settings.CLAUDE_MODELS else prefs["claude_model"],
        }
        jobs.append(job)
        if worker is None or not worker.is_alive():
            worker = threading.Thread(target=run_worker, daemon=True)
            worker.start()
        return dict(job)


def summarize_note(key: str, company: str, draft: str | None = None) -> tuple[bool, dict[str, Any]]:
    """A shorter version of one company's note, from the engine the Interviews tab uses.

    `draft` is a note not saved yet (the note plus an interview's new bullets,
    under review); without it, the saved note is summarized.

    Runs in the request's thread: one call, and the UI waits for it with the
    dialog open. Every failure is a message, never a 500.
    """
    from . import note_summary
    from .llm import default_router

    note = draft if draft is not None else notes.load_notes(paths.notes_file()).get(key, "")
    if len(note_summary.bullets_of(note)) < note_summary.MIN_BULLETS:
        return False, {"msg": f"This note has fewer than {note_summary.MIN_BULLETS} bullets."}
    prefs = settings.load_settings(paths.settings_file())
    engine = prefs["interview_engine"]
    router: Any
    try:
        if engine == "free":
            router = default_router()
            if not router.routes:
                return False, {"msg": "No AI key is turned on. Open Settings, then AI, add one."}
        else:  # both Claude Code engines: summarising needs no lookups
            from .claude_code import ClaudeCodeRouter, executable

            if not executable():
                return False, {"msg": "Claude Code is not installed here (no `claude` command)."}
            router = ClaudeCodeRouter(prefs["claude_model"])
        return True, {"previous": note, "bullets": note_summary.suggest(router, company, note)}
    except Exception as e:
        return False, {"msg": f"Could not summarize: {errors.report(e)}"}


def engines() -> dict[str, dict[str, object]]:
    """Which engines can run on this computer, and what to do about one that
    cannot. Checked on every request, so installing Claude Code or adding a key
    shows without a restart."""
    from .claude_code import executable
    from .llm import default_router

    try:
        free = bool(default_router().routes)
    except Exception:
        free = False
    claude = bool(executable())
    no_claude = (
        "Claude Code is not installed on this computer. Install it "
        "(https://claude.com/claude-code), sign in once by running `claude`, then reload."
    )
    return {
        "free": {"ok": free, "why": "" if free else "Add a free key under Settings, AI."},
        "claude": {"ok": claude, "why": "" if claude else no_claude},
        "claude_agent": {"ok": claude, "why": "" if claude else no_claude},
    }


def listing() -> list[dict[str, Any]]:
    with lock:
        return [dict(j) for j in jobs]


def dismiss(vid: str) -> bool:
    """Drop a failed job from the list. True when one was there."""
    with lock:
        kept = [j for j in jobs if not (j["video_id"] == vid and j["state"] == "failed")]
        removed = len(kept) != len(jobs)
        jobs[:] = kept
    return removed


def run_worker() -> None:
    global worker
    while True:
        with lock:
            job = next((j for j in jobs if j["state"] == "queued"), None)
            if job is None:
                worker = None  # under the lock: a new link sees an idle worker
                return
            job.update(state="running", message="Fetching the transcript…")
        read_one(job)


def read_one(job: dict[str, Any]) -> None:
    """Fetch one interview's transcript and extract it.

    Every failure is kept on the job rather than raised: this is a
    user-initiated fetch of a third-party page, and the ways it can fail (no
    captions, no AI key, every route rate-limited) are all ordinary.
    """
    from .llm import NoRouteAvailable, default_router

    def say(**kw: object) -> None:
        with lock:
            job.update(kw)

    try:
        vid = job["video_id"]
        title = interviews.fetch_title(vid)
        say(title=title)
        published = interviews.fetch_published(vid)
        transcript = interviews.fetch_transcript(vid)
        if not transcript.strip():
            raise errors.UserError("this video has no captions to read")

        engine = job.get("engine") or "free"
        router = None
        if engine == "free":
            router = default_router()
            if not router.routes:
                raise errors.UserError(
                    "no AI key is turned on. Open Settings, then AI, and add one."
                )
        else:
            from .claude_code import executable

            if not executable():
                raise errors.UserError("Claude Code is not installed here (no `claude` command).")

        say(
            message={
                "free": "Reading the transcript and checking names…",
                "claude": "Claude Code is reading the transcript and checking names…",
                "claude_agent": "Claude Code agent is reading and looking names up…",
            }.get(engine, "Reading…")
        )
        from .aggregate import load_all_records

        watchlist = interviews.load_watchlist(paths.config_file())
        extraction = interviews.run_engine(
            engine,
            transcript,
            router=router,
            model=job.get("model") or "sonnet",
            known=interviews.known_companies(load_all_records(paths.data_dir()), watchlist),
            watchlist=watchlist,
            url=job["url"],
            vid=vid,
            title=title,
            published=published,
        )
        interviews.save_extraction(interviews.as_dict(extraction))
        with lock:  # done: the saved card takes its place
            jobs[:] = [j for j in jobs if j is not job]
    except NoRouteAvailable as e:
        say(state="failed", message=f"every LLM route declined: {str(e).splitlines()[0]}")
    except Exception as e:
        say(state="failed", message=errors.report(e))


def mention(video_id: str, company: str) -> dict[str, Any] | None:
    """One company's entry in a saved interview, or None."""
    for row in interviews.load_saved():
        if row.get("video_id") == video_id:
            for c in row.get("companies") or []:
                if c.get("name") == company:
                    return dict(c)
    return None


def note_target(c: dict[str, Any]) -> tuple[str, str]:
    """Where a mention's bullets are filed: the watchlist entry it matched, if any."""
    exchange, ticker = c.get("exchange", ""), c.get("ticker", "")
    if c.get("matched_name"):
        # The watchlist entry is the authority on where the note goes.
        for w in interviews.load_watchlist(paths.config_file()):
            if w.get("name") == c["matched_name"]:
                return w.get("exchange", ""), w.get("ticker", "")
    return exchange, ticker


def preview_bullets(video_id: str, company: str) -> tuple[bool, dict[str, Any]]:
    """What adding would start from: the company's note today and the new bullets,
    for the UI to review (drop repeats, summarize) before anything is written."""
    c = mention(video_id, company)
    if c is None:
        return False, {"msg": "interview or company not found"}
    exchange, ticker = note_target(c)
    if not (exchange and ticker):
        return False, {"msg": "no exchange/ticker to file this under"}
    existing = notes.load_notes(paths.notes_file()).get(notes.note_key(exchange, ticker), "")
    bullets = [str(b) for b in (c.get("bullets") or [])]
    return True, {"exchange": exchange, "ticker": ticker, "existing": existing, "bullets": bullets}


def apply_bullets(
    video_id: str, company: str, text: str | None = None, previous: str | None = None
) -> tuple[bool, str]:
    """File one company's interview bullets in its notes.

    Without `text`, appended, never replacing: the notes are the user's own
    writing, and an interview is one more voice in them rather than the last
    word. With `text`, the note as the user reviewed and confirmed it (repeats
    dropped, maybe summarized) replaces it, guarded by `previous` like any
    replacing save.
    """
    c = mention(video_id, company)
    if c is None:
        return False, "interview or company not found"
    bullets = [str(b) for b in (c.get("bullets") or [])]
    if not bullets:
        return False, "nothing to add"
    exchange, ticker = note_target(c)
    if not (exchange and ticker):
        return False, "no exchange/ticker to file this under"
    if text is None:
        existing = notes.load_notes(paths.notes_file()).get(notes.note_key(exchange, ticker), "")
        fresh = [b for b in bullets if b not in existing]
        text = (existing.rstrip() + "\n" if existing.strip() else "") + "\n".join(fresh)
        previous = None
    saved, msg = notes.save_note(paths.notes_file(), exchange, ticker, text, previous)
    if saved:
        interviews.mark_applied(video_id, company)
    return saved, msg
