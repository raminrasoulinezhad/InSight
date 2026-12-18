# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Alarms + notifications for new insider transactions.

The user sets alarms on a company ("tell me about any insider trade in ATH") or a
person ("tell me whenever Eric Sprott trades, in any company"). After each scrape
`evaluate_and_notify` finds transactions that are new *since the alarm was set*
and pushes a message over the enabled free channels. Compensation events — option
/ rights / warrant grants and their later exercise — are *not* market trades, so
they never alert (see `_alertable`); only genuine buys/sells and the like do.

Channels:

    - Email  — SMTP (e.g. Gmail/Workspace app password), HTML with the InSight
               logo embedded via CID.
    - ntfy   — a free push topic (https://ntfy.sh/<topic>), no credentials.

In both, the company name links to a Google search for its stock price, so an
alert is one tap from the quote instead of a name to go and look up by hand.

State lives in a single JSON file (see paths.notify_file()): {email, ntfy, alarms}.
Each alarm carries a `seen` set of transaction keys so only genuinely new trades
fire; the baseline is captured at creation so pre-existing history never alerts.
Both the baseline and the alerting scan are bounded to ALERT_HORIZON_DAYS, which
keeps `seen` proportional to recent activity instead of to all history, and the
UI is served a projection without it (see public_config).
Sends are best-effort — a failure is reported but never breaks a scrape, and an
alarm's `seen` set is only advanced once at least one channel delivered, so a
transient outage retries on the next scrape.

Every notification generated is stamped with a monotonic index (`#N`, shown in the
message) and appended to an append-only JSONL log beside notify.json (see
notifications.log, beside notify.json). The log records the index, timestamp, target and the
per-channel delivery outcome so any alert — delivered or failed — can be traced
back later for debugging / issue reports.
"""

from __future__ import annotations

import contextlib
import json
import smtplib
import ssl
import threading
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, date, datetime, timedelta
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from importlib import resources
from pathlib import Path
from typing import Any

from . import files, vault
from .aggregate import (
    _person_key,
    _txn_key,
    load_all_records,
    price_looks_wrong,
    usual_prices,
)
from .errors import UserError
from .paths import read_json

_LOGO = resources.files("insight").joinpath("webui", "icon.png")

_DEFAULT: dict[str, Any] = {
    "email": {
        "enabled": False,
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "username": "",
        "password": "",
        "from": "",
        "to": "",
    },
    "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": ""},
    "alarms": [],
}
_MASK = "••••••••"  # returned to the UI instead of the real SMTP password


# ---- storage ------------------------------------------------------------------


# Every read-modify-write of notify.json holds this. Reentrant, because a held
# writer may call another helper that takes it too.
_CFG_LOCK = threading.RLock()


_PASSWORD = "smtp/password"


def _old_secret_file(path: Path) -> Path:
    """Where 0.4 kept the email password: beside notify.json, or on this machine
    when that is in a records folder the user picked."""
    from . import paths

    try:
        here = path.parent.resolve()
        if here == paths.app_dir().resolve() and here != paths.local_dir().resolve():
            return paths.local_dir() / "notify-secrets.json"
    except OSError:
        pass
    return path.with_name("notify-secrets.json")


def load_config(path: Path) -> dict[str, Any]:
    """The alarms and channels. A file that does not parse (a sync conflict) is
    moved aside, not read as empty: the next save would otherwise write "no
    alarms" over it, and with them the email settings."""
    raw = read_json(path)
    stored: dict[str, Any] = raw if isinstance(raw, dict) else {}
    # Build fresh containers (never alias _DEFAULT's dict/list) and shallow-merge
    # the settings sections so newly-added default keys appear for old files.
    email = {**_DEFAULT["email"], **(stored.get("email") or {})}
    email["password"] = ""  # from `password`, only where a message is sent
    return {
        "email": email,
        "ntfy": {**_DEFAULT["ntfy"], **(stored.get("ntfy") or {})},
        "alarms": list(stored.get("alarms") or []),
    }


def save_config(path: Path, cfg: dict[str, Any]) -> None:
    """Write notify.json, which never holds the email password. One an older
    version left there stays until `move_password_out` has encrypted it."""
    email = {k: v for k, v in (cfg.get("email") or {}).items() if k != "password"}
    raw = read_json(path)
    old = (raw.get("email") or {}).get("password") if isinstance(raw, dict) else None
    if old:
        email["password"] = old
    files.write_json(path, {**cfg, "email": email}, indent=2)


def _old_password(path: Path) -> str:
    """One an older version saved in plain text, wherever it kept it."""
    secret = read_json(_old_secret_file(path))
    if isinstance(secret, dict) and "email_password" in secret:
        return str(secret["email_password"] or "")
    raw = read_json(path)
    return str((raw.get("email") or {}).get("password") or "") if isinstance(raw, dict) else ""


def has_old_password(path: Path) -> bool:
    """Whether the records themselves still hold one."""
    raw = read_json(path)
    return isinstance(raw, dict) and bool((raw.get("email") or {}).get("password"))


def password(path: Path) -> str:
    """The email password. Raises VaultLocked when it cannot be read now."""
    old = _old_password(path)
    if old:
        return old
    secret = vault.get(_PASSWORD)
    return secret.reveal() if secret else ""


def move_password_out(path: Path) -> bool:
    """Encrypt a password an older version kept in plain text. True if one was.

    It is in the vault, and read back, before it leaves the old place.
    """
    with _CFG_LOCK:
        old = _old_password(path)
        if old:
            vault.put(_PASSWORD, old)
            _forget_old_password(path)
        return bool(old)


def _forget_old_password(path: Path) -> None:
    raw = read_json(path)
    if isinstance(raw, dict) and (raw.get("email") or {}).pop("password", None):
        files.write_json(path, raw, indent=2)
    _old_secret_file(path).unlink(missing_ok=True)


def _sendable(path: Path) -> dict[str, Any]:
    """The config with everything a message needs. Raises VaultLocked."""
    cfg = load_config(path)
    if cfg["email"].get("enabled"):
        cfg["email"]["password"] = password(path)
    return cfg


# ---- notification log ---------------------------------------------------------
# An append-only JSONL trail of every notification generated, kept beside
# notify.json. Each notification gets a monotonic index (`#N`) that shows up in
# the message and is the reference used when tracing an alert later. The next
# index is derived from the log itself so it survives restarts without a separate
# counter to keep in sync. Logging is best-effort — it must never break a scrape.


def _log_file(path: Path) -> Path:
    """The notification log that sits next to a given notify.json path."""
    return path.with_name("notifications.log")


def _next_index(log_path: Path) -> int:
    """One past the highest index recorded in the log (1 if empty/missing)."""
    last = 0
    if log_path.exists():
        try:
            for line in log_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    last = max(last, int(json.loads(line).get("index", 0)))
                except (ValueError, TypeError):
                    continue
        except OSError:
            return 1
    return last + 1


def _append_log(log_path: Path, entry: dict[str, Any]) -> None:
    """Append one notification record as a JSON line. Never raises."""
    # A debugging aid, not worth failing a scrape over.
    with contextlib.suppress(OSError):
        files.append(log_path, json.dumps(entry) + "\n")


_DETAIL_FIELDS = (
    "issuer_name", "exchange", "ticker", "insider_name", "transaction_type",
    "transaction_date", "shares", "avg_price", "currency", "total_value", "source",
    "usual_price",
)  # fmt: skip


def _trade_detail(rec: dict[str, Any]) -> dict[str, Any]:
    """What the Notifications tab shows to check one alert's price by hand."""
    out = {k: rec.get(k) for k in _DETAIL_FIELDS}
    out["suspect"] = price_looks_wrong(rec.get("avg_price"), rec.get("usual_price"))
    return out


# Alerts of one fetch are logged seconds apart; fetches are hours apart.
# shortcut: a gap splits runs, so two fetches within 15 min read as one; store a
# run id per entry if that ever matters.
_RUN_GAP = timedelta(minutes=15)


def recent_runs(path: Path, limit: int = 10) -> list[dict[str, Any]]:
    """The notifications of the last `limit` fetches, newest first, each as
    {start, end, entries} with its entries in the order they were sent."""
    entries: list[dict[str, Any]] = []
    try:
        lines = _log_file(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            e = json.loads(line)
            e["_t"] = datetime.fromisoformat(e["time"])
        except (ValueError, KeyError, TypeError):
            continue
        entries.append(e)
    entries.sort(key=lambda e: e["_t"])
    runs: list[list[dict[str, Any]]] = []
    for e in entries:
        if runs and e["_t"] - runs[-1][-1]["_t"] <= _RUN_GAP:
            runs[-1].append(e)
        else:
            runs.append([e])
    out = []
    for run in reversed(runs[-limit:]):
        for e in run:
            del e["_t"]
        out.append({"start": run[0]["time"], "end": run[-1]["time"], "entries": run})
    return out


# ---- alarms -------------------------------------------------------------------


def alarm_key(alarm: dict[str, Any]) -> str:
    """Stable identity used for de-dup and for the UI to mark active bells."""
    if alarm.get("type") == "person":
        return "person:" + _person_key(alarm.get("name", ""))
    return f"company:{(alarm.get('exchange') or '').upper()}:{(alarm.get('ticker') or '').upper()}"


def _matches(alarm: dict[str, Any], rec: dict[str, Any]) -> bool:
    if alarm.get("type") == "person":
        return _person_key(rec.get("insider_name", "")) == _person_key(alarm.get("name", ""))
    return (rec.get("exchange") or "").upper() == (alarm.get("exchange") or "").upper() and (
        rec.get("ticker") or ""
    ).upper() == (alarm.get("ticker") or "").upper()


def _matching_keys(alarm: dict[str, Any], records: list[dict[str, Any]]) -> set[str]:
    return {_key(r) for r in records if _matches(alarm, r)}


def _key(rec: dict[str, Any]) -> str:
    return "|".join(str(x) for x in _txn_key(rec))


# How far back a transaction can be and still be worth an alert.
#
# This bounds the `seen` set, which is the whole point. `seen` exists to answer
# "did I already alert on this trade?", and it used to be re-baselined to an
# alarm's *entire* matching history on every fire — so it grew forever. Across
# 103 alarms that reached 28,604 keys and a 3.1 MB notify.json, re-read and
# re-written on every scrape.
#
# Restricting the records considered for alerting to this window means a key
# older than the window can never fire again, so it is safe to forget: the set
# now stays proportional to recent activity rather than to all history.
#
# The trade-off is real: a scrape that backfills a genuinely old filing (SEDI
# serves up to 24 months) will not alert on it. That is the intended behaviour —
# an alert about a trade from last year is noise, not news.
ALERT_HORIZON_DAYS = 90


def _recent(records: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
    """Records inside the alerting horizon (see ALERT_HORIZON_DAYS)."""
    cutoff = ((today or date.today()) - timedelta(days=ALERT_HORIZON_DAYS)).isoformat()
    return [r for r in records if (r.get("transaction_date") or "") >= cutoff]


def add_alarm(path: Path, spec: dict[str, Any], data_dir: Path) -> tuple[bool, str]:
    """Create an alarm, baselining `seen` to current transactions so only trades
    that arrive *after* now will fire. De-dupes on alarm_key."""
    atype = spec.get("type")
    if atype == "person":
        name = (spec.get("name") or "").strip()
        if not name:
            return False, "missing insider name"
        alarm = {"type": "person", "name": name, "label": spec.get("label") or name}
    elif atype == "company":
        exch = (spec.get("exchange") or "").upper()
        ticker = (spec.get("ticker") or "").upper()
        if not (exch and ticker):
            return False, "missing exchange/ticker"
        alarm = {
            "type": "company",
            "exchange": exch,
            "ticker": ticker,
            "label": spec.get("label") or f"{exch}:{ticker}",
        }
    else:
        return False, "alarm type must be 'company' or 'person'"

    with _CFG_LOCK:
        cfg = load_config(path)
        if any(alarm_key(a) == alarm_key(alarm) for a in cfg["alarms"]):
            return False, f"Alarm for {alarm['label']} already exists"

        # Baseline against the alerting horizon only: trades older than that can
        # never fire anyway (see ALERT_HORIZON_DAYS), so recording them would just
        # bloat the alarm from birth.
        records = _recent(load_all_records(data_dir))
        alarm["id"] = uuid.uuid4().hex[:12]
        alarm["created"] = datetime.now(UTC).isoformat(timespec="seconds")
        alarm["seen"] = sorted(_matching_keys(alarm, records))  # baseline: existing trades
        cfg["alarms"].append(alarm)
        save_config(path, cfg)
        return True, f"Alarm set for {alarm['label']}"


def absorb_into_baselines(path: Path, records: list[dict[str, Any]]) -> int:
    """Mark these trades as already seen by every alarm they match.

    For data that is new to the app but not news: the first search for a
    followed insider brings in their trades in every company, not only the
    watchlist ones the alarm has been watching, and the recent ones would all
    fire at once as a single wall of "new" trades. Only the alerting horizon
    matters, as anywhere else. Returns how many alarms were touched.
    """
    if not path.exists() or not records:
        return 0
    with _CFG_LOCK:
        cfg = load_config(path)
        recent = _recent(records)
        touched = 0
        for alarm in cfg["alarms"]:
            keys = _matching_keys(alarm, recent)
            seen = set(alarm.get("seen", []))
            if keys - seen:
                alarm["seen"] = sorted(seen | keys)
                touched += 1
        if touched:
            save_config(path, cfg)
        return touched


def notify_holder(path: Path, name: str, lines: list[str]) -> bool:
    """Send a followed holder's quarter-end change, if they have a person alarm.

    No alarm means the change is only stored. `lines` must already name the
    quarter-end date. Returns whether a channel accepted the message.
    """
    if not lines or not path.exists():
        return False
    cfg = load_config(path)
    alarm = next(
        (
            a
            for a in cfg.get("alarms", [])
            if a.get("type") == "person"
            and _person_key(str(a.get("name") or "")) == _person_key(name)
        ),
        None,
    )
    if alarm is None:
        return False
    log_path = _log_file(path)
    index = _next_index(log_path)
    label = str(alarm.get("label") or name)
    title = _title(label)
    ok, _err, channels = _deliver(cfg, title, lines, label, index)
    _append_log(
        log_path,
        {
            "index": index,
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": "holder",
            "alarm_id": alarm.get("id"),
            "alarm_key": alarm_key(alarm),
            "label": label,
            "title": title,
            "lines": lines,
            "delivered": ok,
            "channels": channels,
        },
    )
    return ok


def followed_insiders(path: Path) -> list[str]:
    """The insiders the user follows: everyone with a person alarm, in the
    order the alarms were set, each once."""
    names: dict[str, str] = {}
    for alarm in load_config(path)["alarms"] if path.exists() else []:
        if alarm.get("type") == "person" and (alarm.get("name") or "").strip():
            names.setdefault(_person_key(alarm["name"]), alarm["name"].strip())
    return list(names.values())


def remove_alarm(path: Path, alarm_id: str) -> tuple[bool, str]:
    with _CFG_LOCK:
        cfg = load_config(path)
        before = len(cfg["alarms"])
        cfg["alarms"] = [a for a in cfg["alarms"] if a.get("id") != alarm_id]
        if len(cfg["alarms"]) == before:
            return False, "alarm not found"
        save_config(path, cfg)
        return True, "Alarm removed"


# ---- message building ---------------------------------------------------------


def _fmt_money(v: float | None, cur: str) -> str:
    if not v:
        return (cur or "$") + "0"
    a = abs(v)
    if a >= 1e9:
        s = f"{v / 1e9:.2f}B"
    elif a >= 1e6:
        s = f"{v / 1e6:.2f}M"
    elif a >= 1e3:
        s = f"{v / 1e3:.1f}K"
    else:
        s = f"{v:.0f}"
    return (cur + " " if cur else "$") + s


def _num(v: float) -> str:
    """Compact number: 50.50 -> '50.5', 50.0 -> '50', 1234.5 -> '1,234.5'."""
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def _price_suffix(rec: dict[str, Any]) -> str:
    """' (~50.5 CAD each)' from avg_price, falling back to total value.

    A price far from the company's usual one (`usual_price`, set by the caller)
    is said to be as filed, with the usual price beside it, so a slip in the
    filing is not read as a real trade price.
    """
    cur = rec.get("currency") or ""
    price = rec.get("avg_price")
    usual = rec.get("usual_price")
    if price and usual and price_looks_wrong(price, usual):
        unit = f" {cur}" if cur else ""
        return f" (filed at {_num(price)}{unit} each, which looks wrong: usually ~{_num(usual)})"
    if price:
        return f" (~{_num(price)} {cur} each)" if cur else f" (~{_num(price)} each)"
    val = rec.get("total_value")
    return f" ({_fmt_money(val, cur)})" if val else ""


# A notification names a company but gives the reader no way to act on it, and
# looking one up by hand on a phone is exactly the friction that makes an alert
# get ignored. Both channels can carry a link, so the company name becomes one:
# a Google search for its stock price, which lands on the quote card with the
# chart and the news under it.
#
# A search rather than a direct google.com/finance/quote/TICKER:EXCHANGE URL,
# because that needs the exchange code *Google* uses (TSE, CVE, CNSX, ...) rather
# than the one in our records, and a wrong code is a dead page. A search degrades
# gracefully instead: worst case the reader sees results, not a 404.
_GOOGLE_SEARCH = "https://www.google.com/search?q="


def company_name(rec: dict[str, Any]) -> str:
    """What to call the company in an alert: its name, or the ticker if unnamed."""
    return (rec.get("issuer_name") or rec.get("ticker") or "").strip()


def company_url(rec: dict[str, Any]) -> str:
    """A 'NAME stock price' Google search for the company, or '' if unidentified."""
    name = company_name(rec)
    if not name:
        return ""
    return _GOOGLE_SEARCH + urllib.parse.quote_plus(f"{name} stock price")


def company_links(records: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(name, url) per distinct company in a notification, in first-seen order.

    A company alarm yields one; a person alarm yields one per company they filed
    against, which is what makes the phone buttons worth having.
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for rec in records:
        url = company_url(rec)
        if url and url not in seen:
            seen.add(url)
            out.append((company_name(rec), url))
    return out


def _describe_parts(rec: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Split the sentence at the two words a reader acts on: the verb and the
    company. Returns (before, verb, between, issuer, after).

    The verb is what the alert is actually about — bought or sold — so each
    channel emphasises it with whatever its medium allows, and the company name
    is what the reader wants to look up, so each channel links it. Splitting
    here means the wording is written once and the renderers only differ in how
    they mark those two pieces up.
    """
    ttype = (rec.get("transaction_type") or "").lower()
    if "buy" in ttype:
        action = "bought"
    elif "sell" in ttype:
        action = "sold"
    else:
        action = rec.get("transaction_type") or "traded"
    who = rec.get("insider_name") or "An insider"
    issuer = company_name(rec)
    shares = rec.get("shares")
    sh = f"{shares:,} shares of " if shares else ""
    date = rec.get("transaction_date")
    when = f" on {date}" if date else ""
    return f"{who} ", action, f" {sh}", issuer, f"{_price_suffix(rec)}{when}"


def _describe(rec: dict[str, Any]) -> str:
    """A brief one-line sentence: who did what, how many shares, at what price, when.

    The verb is upper-cased because this text goes to phone push and the log,
    neither of which renders bold — capitals are the only emphasis a plain-text
    push notification has. The buy/sell date always appears; it's what
    distinguishes an alert.
    """
    before, verb, mid, issuer, after = _describe_parts(rec)
    return f"{before}{verb.upper()}{mid}{issuer}{after}"


def _describe_html(rec: dict[str, Any]) -> str:
    """The same sentence for email, with the verb actually bold, the company name
    a link to its quote, and everything escaped. Normal case here — the medium
    supports real emphasis, so shouting would be redundant."""
    before, verb, mid, issuer, after = _describe_parts(rec)
    url = company_url(rec)
    name = (
        f'<a href="{_esc(url)}" style="color:#58a6ff;text-decoration:underline">{_esc(issuer)}</a>'
        if url
        else _esc(issuer)
    )
    return f"{_esc(before)}<b>{_esc(verb)}</b>{_esc(mid)}{name}{_esc(after)}"


def _email_html(
    label: str, lines: list[str], index: int, html_lines: list[str] | None = None
) -> str:
    """`html_lines` carries pre-marked-up sentences (verb bolded). Without them
    the plain `lines` are escaped as-is, which is what the test alert uses."""
    body_lines = html_lines if html_lines is not None else [_esc(x) for x in lines]
    items = "".join(f"<li style='margin:6px 0'>{x}</li>" for x in body_lines)
    wrap = (
        "font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;"
        "background:#0e1116;color:#e6edf3;padding:24px;border-radius:12px;max-width:600px"
    )
    muted = "color:#8b949e"
    return (
        f'<div style="{wrap}">'
        '<div style="display:flex;align-items:center;gap:12px;margin-bottom:12px">'
        '<img src="cid:insightlogo" width="36" height="36" alt="InSight"'
        ' style="border-radius:8px"/>'
        '<h2 style="margin:0;font-size:18px">InSight alert</h2></div>'
        f'<p style="{muted};margin:0 0 12px">New insider activity for '
        f'<b style="color:#e6edf3">{_esc(label)}</b>:</p>'
        f'<ul style="padding-left:18px;margin:0">{items}</ul>'
        f'<p style="{muted};font-size:12px;margin-top:18px">You set this alarm in InSight. '
        "Open the app to review, or delete the alarm from the Alarms tab. "
        f"<br>Notification #{index} — quote this when reporting an issue.</p>"
        "</div>"
    )


def _esc(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---- channels -----------------------------------------------------------------


def send_email(email_cfg: dict[str, Any], subject: str, html: str, text: str) -> None:
    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = email_cfg.get("from") or email_cfg["username"]
    msg["To"] = email_cfg["to"]
    alt = MIMEMultipart("alternative")
    msg.attach(alt)
    alt.attach(MIMEText(text, "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    try:
        img = MIMEImage(_LOGO.read_bytes())
        img.add_header("Content-ID", "<insightlogo>")
        img.add_header("Content-Disposition", "inline", filename="insight.png")
        msg.attach(img)
    except (FileNotFoundError, OSError):
        pass  # logo optional
    host = email_cfg.get("smtp_host") or "smtp.gmail.com"
    port = int(email_cfg.get("smtp_port") or 587)
    ctx = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls(context=ctx)
        s.login(email_cfg["username"], email_cfg["password"])
        s.send_message(msg)


# ntfy's own cap: it accepts at most three action buttons per notification.
_NTFY_MAX_ACTIONS = 3


def _ascii(s: str) -> str:
    """HTTP headers are ASCII; accented issuer names must not break the send."""
    return s.encode("ascii", "replace").decode("ascii")


def _ntfy_actions(links: list[tuple[str, str]]) -> str:
    """The `Actions` header: one 'view' button per company, up to ntfy's three.

    Labels are quoted because a company name may contain the comma and semicolon
    that separate the header's own fields; embedded quotes are dropped rather
    than escaped, since no issuer name needs one.
    """
    parts = []
    for name, url in links[:_NTFY_MAX_ACTIONS]:
        label = _ascii(name).replace('"', "").strip()[:28] or "Open"
        parts.append(f'view, "{label}", {url}')
    return "; ".join(parts)


def send_ntfy(
    ntfy_cfg: dict[str, Any],
    title: str,
    message: str,
    links: list[tuple[str, str]] | None = None,
) -> None:
    """Push one alert. `links` turns the notification itself into a shortcut:
    tapping it opens the first company's quote (`Click`), and when several
    companies are involved each gets its own button (`Actions`)."""
    server = (ntfy_cfg.get("server") or "https://ntfy.sh").rstrip("/")
    topic = ntfy_cfg["topic"]
    headers = {
        "Title": _ascii(title),  # header must be ASCII
        "Tags": "chart_with_upwards_trend",
        "User-Agent": "InSight",
    }
    if links:
        headers["Click"] = links[0][1]
        if len(links) > 1:
            headers["Actions"] = _ntfy_actions(links)
    req = urllib.request.Request(f"{server}/{topic}", data=message.encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def _title(label: str) -> str:
    """The notification title/subject: always starts with InSight and names *what*
    it fired for (a company or a person) — never a bare count of trades. The
    reference index lives in the body, not the title."""
    return f"InSight: {label}"


def _deliver(
    cfg: dict[str, Any],
    title: str,
    lines: list[str],
    label: str,
    index: int,
    html_lines: list[str] | None = None,
    links: list[tuple[str, str]] | None = None,
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Send one notification over every enabled channel.

    Returns (any_ok, joined_err, channels) where `channels` records the per-channel
    outcome for the notification log. Email subject and ntfy title share `title`;
    the reference index `#N` is carried in the message body (not the title).
    Kept terse: a single transaction stands on its own line; several are bulleted.
    `links` are the companies involved: email already carries them inside
    `html_lines`, ntfy takes them as headers since its body is plain text.
    """
    body = lines[0] if len(lines) == 1 else "\n".join("• " + x for x in lines)
    text = f"{body}\n\n#{index}"  # reference index for tracing this notification later
    any_ok = False
    errs = []
    channels: list[dict[str, Any]] = []
    email_cfg = cfg.get("email", {})
    if email_cfg.get("enabled") and email_cfg.get("username") and email_cfg.get("to"):
        try:
            send_email(email_cfg, title, _email_html(label, lines, index, html_lines), text)
            any_ok = True
            channels.append({"channel": "email", "ok": True})
        except Exception as e:  # report, never crash a scrape
            said = vault.scrub(f"{type(e).__name__}: {e}")
            errs.append(f"email: {said}")
            channels.append({"channel": "email", "ok": False, "error": said})
    ntfy_cfg = cfg.get("ntfy", {})
    if ntfy_cfg.get("enabled") and ntfy_cfg.get("topic"):
        try:
            send_ntfy(ntfy_cfg, title, text, links)
            any_ok = True
            channels.append({"channel": "ntfy", "ok": True})
        except Exception as e:
            said = vault.scrub(f"{type(e).__name__}: {e}")
            errs.append(f"ntfy: {said}")
            channels.append({"channel": "ntfy", "ok": False, "error": said})
    return any_ok, "; ".join(errs), channels


# ---- evaluation ---------------------------------------------------------------

# Insider filings include compensation/administrative events — option, rights and
# warrant *grants* and their later *exercise* — that aren't market buys/sells. The
# user only wants alerts for genuine trades, so any transaction type mentioning a
# grant or an exercise is skipped for notification purposes. Matching on the words
# (not a fixed list) covers every SEDI variant: "Grant of options/rights/warrants",
# "Exercise of rights/options/warrants", "Exercise for cash", … and survives new
# wording. Note this affects alerts ONLY — such rows still appear in the app views.
# Shares withheld to pay the tax on vesting (SEC code F) are the same kind of
# event, and arrive with every vesting. So are payroll and dividend-reinvestment
# plan purchases, gifts and stock dividends (EDGAR's "Gift", SEDI's codes 30
# and 47, "Stock dividend").
_ALERT_SKIP_WORDS = ("grant", "exercise", "withholding", "plan", "gift", "dividend")


def _alertable(rec: dict[str, Any]) -> bool:
    """True unless the transaction is a grant or exercise (never worth an alert)."""
    ttype = (rec.get("transaction_type") or "").lower()
    return not any(word in ttype for word in _ALERT_SKIP_WORDS)


def evaluate_and_notify(path: Path, data_dir: Path) -> dict[str, Any]:
    """Fire any alarm whose target has transactions new since it was last seen.

    Called at the end of every scrape/refresh. Best-effort: never raises.
    """
    if not path.exists():
        return {"sent": 0, "checked": 0}
    alarms = load_config(path)["alarms"]
    if not alarms:
        return {"sent": 0, "checked": 0}
    try:
        cfg = _sendable(path)
    except vault.VaultLocked as exc:
        # The trades are saved but not marked as seen, so the next run with the
        # password sends these alerts.
        return {"sent": 0, "checked": len(alarms), "errors": [f"No alerts sent yet. {exc}"]}
    alarms = cfg["alarms"]

    every = load_all_records(data_dir)
    if not every:
        # No data at all (folder not mounted, store unreadable). Trimming `seen`
        # against nothing would re-send 90 days of alerts on the next good run.
        return {"sent": 0, "checked": len(alarms)}
    usual = usual_prices(every)
    records = _recent(every)
    by_key = {_key(r): r for r in records}
    log_path = _log_file(path)
    index = _next_index(log_path)
    sent = 0
    errors: list[str] = []
    changed = False

    for alarm in alarms:
        current = _matching_keys(alarm, records)
        seen = set(alarm.get("seen", []))
        # Forget keys that have aged out of the horizon (or vanished from the
        # data). They can no longer appear in `current`, so they can no longer
        # fire — keeping them only grows the file. This also migrates alarms
        # created before the horizon existed, whose `seen` holds all history.
        trimmed = seen & current
        if len(trimmed) != len(seen):
            alarm["seen"] = sorted(trimmed)
            seen = trimmed
            changed = True
        new = current - seen
        if not new:
            continue
        recs = sorted(
            (by_key[k] for k in new if k in by_key),
            key=lambda r: r.get("transaction_date") or "",
        )
        recs = [
            {**r, "usual_price": usual.get(f"{r.get('exchange')}:{r.get('ticker')}".upper())}
            for r in recs
            if _alertable(r)  # drop grants / option exercises
        ]
        if not recs:
            # Only compensation events arrived — nothing to alert, but fold them
            # into the baseline so they aren't re-examined on every future scrape.
            alarm["seen"] = sorted(current)
            changed = True
            continue
        lines = [_describe(r) for r in recs]
        html_lines = [_describe_html(r) for r in recs]
        links = company_links(recs)
        label = alarm.get("label", alarm_key(alarm))
        title = _title(label)
        ok, err, channels = _deliver(cfg, title, lines, label, index, html_lines, links)
        _append_log(
            log_path,
            {
                "index": index,
                "time": datetime.now(UTC).isoformat(timespec="seconds"),
                "kind": "alarm",
                "alarm_id": alarm.get("id"),
                "alarm_key": alarm_key(alarm),
                "label": label,
                "title": title,
                "lines": lines,
                "trades": [_trade_detail(r) for r in recs],
                "delivered": ok,
                "channels": channels,
            },
        )
        index += 1
        if err:
            errors.append(err)
        if ok:
            # advance the baseline only on successful delivery so failures retry
            alarm["seen"] = sorted(current)
            changed = True
            sent += 1

    if changed:
        # Sending took a while; an alarm added or removed meanwhile must survive,
        # so only `seen` is carried onto the file as it is now.
        seen_by_id = {a.get("id"): a.get("seen", []) for a in alarms}
        with _CFG_LOCK:
            fresh = load_config(path)
            for a in fresh["alarms"]:
                if a.get("id") in seen_by_id:
                    a["seen"] = seen_by_id[a.get("id")]
            save_config(path, fresh)
    return {"sent": sent, "checked": len(alarms), "errors": errors}


# ---- API helpers --------------------------------------------------------------


# What the UI actually needs about an alarm: enough to list it and to light up
# the right 🔔. Everything else — notably the `seen` key set — is bookkeeping.
_PUBLIC_ALARM_FIELDS = ("id", "type", "label", "name", "exchange", "ticker", "created")


def _public_alarm(alarm: dict[str, Any]) -> dict[str, Any]:
    return {k: alarm[k] for k in _PUBLIC_ALARM_FIELDS if k in alarm}


def public_config(path: Path) -> dict[str, Any]:
    """Config for the settings UI, with the SMTP password masked.

    Alarms are projected down to the fields the UI renders. They used to be sent
    verbatim, which meant every page load shipped each alarm's `seen` set — 2.8 MB
    of transaction keys the browser never looks at, against 56 KB for the actual
    insider data. A whitelist rather than dropping `seen` by name, so a future
    bookkeeping field doesn't silently start being published too.
    """
    cfg = load_config(path)
    email = dict(cfg["email"])
    try:
        email["password"] = _MASK if password(path) else ""
    except vault.VaultLocked:
        email["password"] = _MASK
    return {
        "email": email,
        "ntfy": cfg["ntfy"],
        "alarms": [_public_alarm(a) for a in cfg["alarms"]],
    }


def save_settings(path: Path, incoming: dict[str, Any]) -> None:
    """Persist email/ntfy settings; keep the stored password if the UI sent the
    mask (so editing other fields doesn't wipe the secret)."""
    with _CFG_LOCK:
        cfg = load_config(path)
        email = {**cfg["email"], **(incoming.get("email") or {})}
        new = (incoming.get("email") or {}).get("password")
        # Else whoever is at the page for a minute could have it sent to a server of theirs.
        goes_to = ("smtp_host", "smtp_port", "username")
        if new in (None, _MASK) and any(str(email[k]) != str(cfg["email"][k]) for k in goes_to):
            try:
                saved = bool(password(path))
            except vault.VaultLocked:
                saved = True
            if saved:
                raise UserError("Type the email password again to use it with another server.")
        if new is not None and new != _MASK:
            if new:
                vault.put(_PASSWORD, str(new))
            else:
                vault.delete(_PASSWORD)
            _forget_old_password(path)
        cfg["email"] = email
        cfg["ntfy"] = {**cfg["ntfy"], **(incoming.get("ntfy") or {})}
        save_config(path, cfg)


def send_test(path: Path) -> tuple[bool, str]:
    cfg = _sendable(path)
    lines = ["Test alert — notifications are working."]
    label = "Test"
    log_path = _log_file(path)
    index = _next_index(log_path)
    title = _title(label)
    ok, err, channels = _deliver(cfg, title, lines, label, index)
    if not channels:  # nothing configured — no notification was generated
        return False, "No channel enabled/configured."
    _append_log(
        log_path,
        {
            "index": index,
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": "test",
            "label": label,
            "title": title,
            "lines": lines,
            "delivered": ok,
            "channels": channels,
        },
    )
    if ok and not err:
        return True, f"Test sent (#{index})."
    if ok:
        return True, f"Test sent (#{index}; some channels failed: {err})"
    return False, err
