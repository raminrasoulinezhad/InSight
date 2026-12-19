<p align="center">
  <img src="assets/logo.png" alt="InSight — Uncovering Insider Intelligence" width="360" />
</p>

# InSight

See what **company insiders** — directors, officers, big shareholders, and the
companies themselves — are **buying and selling** across a watchlist of Canadian
and US stocks.

Everything runs on your own machine. No account, no cloud, no subscription.

---

## 1. Install

**Step 1 — install `uv`**, a small free tool that sets everything up. One line:

- **macOS / Linux**
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Windows** (PowerShell)
  ```powershell
  powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

Close and reopen your terminal afterwards.

**Step 2 — install InSight.** Same command on every OS:

```bash
uv tool install git+https://github.com/raminrasoulinezhad/InSight
```

**Step 3 — download the browser** it uses to fetch data (once):

```bash
uv tool run --from playwright playwright install chromium
```

You now have two commands:

- **`insight`** — the app
- **`insight-scrape`** — the data collector

Later: `uv tool upgrade insight` to update, `uv tool uninstall insight` to remove.

---

## 2. Use it

```bash
insight            # opens in your browser
insight --window   # opens as its own app window
```

Open it as often as you like: there is one InSight running, and each launch
opens another window on it. With `--window`, closing the last window stops
InSight, also for a browser tab that was using it.

To get fresh numbers, click **↻ Fetch all** in the app (or run
`insight-scrape`, then reload).

### What you can do

- **Search** — filter by company, ticker, or insider name.
- **Filter** — show only net buyers, net sellers, or institutions.
- **Time range** — opens on the **last 2 weeks**; widen it up to 2 years. Short
  is the default because it keeps the app instant.
- **Notes 📝** — keep your own notes on any company, shown above its activity.
  Writes as a bullet list: **Enter** for the next bullet, **Ctrl+Enter** to save,
  **Esc** to discard.
- **Follow a name** — click an insider to see everything *they* traded; click a
  company on their card to jump there. **← Back** (or **Alt+←**) retraces up to
  10 steps.
- **Add a company** — type a name in *“Add a company…”* and pick the right match.
- **Remove a company** — **✕ Remove** on any company.

Each company shows one card per insider: buys vs. sells, share counts, dollar
amounts, and the latest trade date. A purple **Buyback** badge means the company
is buying its own shares.

### Settings ⚙ (top right)

| Page | What's there |
|---|---|
| **Startup** | Open InSight automatically when you log in. |
| **Portfolio** | Broker logins, the currency, hiding the numbers, and bringing in MoneyTor. |
| **Taxes** | Each person's income range, for the *Tax fit* column. |
| **Appearance** | Ten themes, plus **Match my system** to follow your computer's light/dark setting. |
| **Notifications** | Email / phone-push setup for alerts (see §4). |
| **Security** | Set a passphrase, and choose whether InSight asks for it each time it opens. |
| **Data sources** | The contact email the SEC asks for. |

Themes are shelved **Dark** (Dark, Midnight, Terminal, ☕ Caramel, ✦ Chic) and
**Light** (Light, Newsprint, 🌿 Sage, 🍋 Lemon, 🍁 Canadian). With **Match my
system** ticked, pick one from each shelf and InSight switches between them by
itself.

---

## 3. Where the data comes from

InSight reads the two official records: **SEDI** for Canadian companies and
**SEC EDGAR** for US ones. **↻ Fetch all** runs both. (MarketBeat was a third
source until Dec 2026, when it began refusing automated access; trades already
saved from it still show.)

| | SEDI (Canada) | SEC EDGAR (US) |
|---|---|---|
| **Covers** | *Every* Canadian filing, incl. TSX-V and CSE micro-caps | *Every* US Form 4 (buys, sales, grants, exercises) |
| **Speed** | Drives a minimized browser; may ask you to solve a CAPTCHA once | Automatic, unattended; ~3 min for a first fetch, seconds after |
| **Needs** | Nothing | A contact email, under **Settings ▸ Data sources**; no account, no key |
| **Use it** | **↻ Fetch all**, or `insight-scrape --source sedi` | **↻ Fetch all**, or `insight-scrape` |

The SEC asks every automated client to name a contact email, so it can ask a
misbehaving tool to slow down before blocking it. InSight sends it only to
sec.gov and stays at half the SEC's speed limit. Without one, US companies are
not fetched.

SEDI is Canada's official insider-filing system — the authoritative source, and
the only one that sees small venture names. It is bot-protected, so it can't run
unattended:

- A real browser runs it, **minimized** so it stays out of your way. It pops
  itself up only if a CAPTCHA appears — solve it **once** and the login is
  remembered for later runs, then it minimizes again.
- Only Canadian companies on your watchlist are fetched.
- **A progress bar** under the toolbar tracks it, naming the company being
  fetched (*“Fetching 3 of 7 — West Red Lake Gold”*). It takes a few minutes;
  the bar is how you know it's working and not stuck.
- Where a company has a saved SEDI report, a **⛏ SEDI report** link appears on
  its card and opens the official page.

Both sources merge into the same view.

### Portfolio 💼

Your own holdings at **Questrade** and **Wealthsimple**, for you and your family, added up
in one place. Until you add a login, the tab shows an invented example.

1. Open **Settings ⚙ ▸ Portfolio** and add a person with their login. Logins are encrypted
   and stay on your computer. InSight reads balances. It never trades.
2. On the **Portfolio** tab press **Refresh balances**. If Wealthsimple wants a sign-in
   code, a box asks for it.

- **Tick people and accounts** to see only those. Sort by clicking a column.
- **Search** by symbol or name, or by column: `sector: energy class: etf`. Ctrl+F goes there.
- **Click a symbol** for its price chart, and **Tax fit** for why a holding suits an account.
- **Hide numbers** when others can see your screen. Amounts and share counts go, and
  percentages stay. With a passphrase set, showing them again asks for it.
- **If one login fails,** the others still update. The failed one keeps its last balances, and
  the page and the reports say how old they are, or that they are missing.
- **PDF report / Text report** saves what is ticked. The file is not encrypted.

A Questrade token works once, and InSight replaces it at every refresh, so use one login in
one program only. Wealthsimple has no official way in for programs, so that part can stop
working when they change theirs. Tax fit is an estimate, not advice.

### Interviews 🎙

The **Interviews** tab reads what people *say*, next to what insiders *do*.

1. Paste a YouTube interview link and press **Enter** (or click **Analyse**).
   It is read in the background: paste the next link straight away, or keep
   using the app. Waiting and running links are listed on the tab.
2. InSight reads the video's captions and pulls out every company discussed,
   as short bullets in the speaker's own words, each tagged with who said it
   and when: *[Rick Rule - Aug 13 2026] Execution has been superb.* A **▶ 12:30**
   link opens the video where the company comes up.
3. Misheard names ("Magotteaux" for Mogotes Metals) are looked up against the
   listings and the companies InSight already knows. A name still in doubt is
   marked **name unsure**.
4. Companies you already follow get **+ Add comments to notes**.
5. Companies you don't are listed under **Add suggested companies**, where one
   click adds the company *and* files the comments against it.

Nothing is written until you click. Bullets are what the speaker said, not
fact, and many such interviews are paid promotion, so read them that way.

**Who reads it** is a choice beside the link box, remembered for next time:

| Choice | Needs | Good to know |
|---|---|---|
| **Free models** | a free key, e.g. OpenRouter, under **Settings ▸ AI** (or in `.env`, see `.env.example`) | No cost. About 50 requests a day on a free OpenRouter account, so 3 to 12 interviews. Name checks are weaker. |
| **Claude Code** | [Claude Code](https://claude.com/claude-code) installed and signed in (run `claude` once) | Uses your own Claude plan. Same steps as the free models, much better at names. |
| **Claude Code agent** | the same | One run that also searches the web to place a name. The best names; uses more of your plan. |

A choice this computer cannot run is greyed out, with what to install or add.
InSight never sees your Claude login: it runs your own `claude` command, with
your Claude Code settings, hooks and MCP servers left out.

> **Upgrading from an older InSight?** This tab added a dependency, so update
> the installed copy once (`uv tool upgrade insight`) or the tab will report
> that the transcript reader is missing.

### Chasing one insider

InSight normally works company-first: you see an insider because a company they
traded in was collected. So if someone you follow trades in a company you don't
track, **you can't see it**.

To go the other way — start from the person:

1. Open the **Insiders** tab and find them.
2. Click **⛏ Find companies** on their card.
3. A minimized browser does the work, popping up only for a CAPTCHA. After a
   couple of minutes you get every company that person has filed against, with
   **+ Add** on the ones missing from your watchlist.
4. Click **↻ Fetch all** afterwards to pull the new company's history.

Adding only puts the company on your list — until you refresh, its card is empty.

Same thing from the terminal:

```bash
insight-scrape --insider Sprott
```

Companies whose name can't be matched to a ticker are still listed, marked
**no ticker** — usually tiny venture names. Add those by hand.

---

## 4. Alerts (optional)

Get told when a **new** insider trade appears for a company or person you care
about.

1. Click **🔔** on any company card or insider to set an alarm.
2. Manage them on the **Alarms** tab, split into **Companies** and **Insiders**.
3. Set up *how* you're told — once — in **Settings ⚙ → Notifications**.

Only trades that arrive *after* you set the alarm will fire, so your existing
history won't spam you. Alarms are checked after each refresh.

Two free channels, use either or both:

### Email (via Gmail)

Gmail won't accept your normal password — it needs a one-time **App Password**.

1. Turn on **2-Step Verification** at
   [myaccount.google.com](https://myaccount.google.com) → **Security**.
   (App Passwords don't exist without it.)
2. Go to [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords),
   name it `InSight`, click **Create**. **Copy the 16-character password now** —
   it's shown once.
3. Fill in **Settings ⚙ → Notifications → 📧 Email (SMTP)**:

   | Field | Value |
   |---|---|
   | **Enabled** | ✅ |
   | **SMTP host** | `smtp.gmail.com` |
   | **SMTP port** | `587` |
   | **Username** | your Gmail address |
   | **App password** | the 16 characters from step 2 |
   | **From** | your Gmail address |
   | **Send to** | usually the same address |

4. Click **Save settings**, then **Send test**.

> Free Gmail allows ~500 emails/day — far beyond what personal alerts need.

### Phone push (via ntfy)

No account, no credentials — just a topic name you pick.

1. Install **ntfy** from the
   [App Store](https://apps.apple.com/us/app/ntfy/id1625396347) or
   [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy).
2. Tap **+** and enter a **long, hard-to-guess** topic — anyone who knows it can
   push to you, so treat it like a password.
3. Fill in **Settings ⚙ → Notifications → 🔔 Push (ntfy.sh)**:

   | Field | Value |
   |---|---|
   | **Enabled** | ✅ |
   | **Server** | `https://ntfy.sh` — the host only |
   | **Topic** | your topic, e.g. `insight-alerts-pick-your-own` |

4. Click **Save settings**, then **Send test**.

> The push URL is *Server* + `/` + *Topic*. Don't paste the topic into Server.

---

## 5. Desktop shortcut (optional)

- **Linux** — from a clone of this project: `./install-desktop.sh`
- **macOS / Windows** — run `insight --window`, or make a shortcut to it.

---

## Where is my data?

In a personal folder, so nothing is lost if you move or delete the project:

| OS | Folder |
|---|---|
| Linux | `~/.local/share/InSight` |
| macOS | `~/Library/Application Support/InSight` |
| Windows | `%LOCALAPPDATA%\InSight` |

**If the folder gets big**, it's safe to reclaim. Nothing below loses any trades.

```bash
insight-scrape --prune-snapshots      # delete dated files already merged
insight-scrape --prune-browser-cache  # clear the browser caches
```

- Every refresh saves a dated file, and those files repeat each other heavily.
  InSight keeps one combined copy (`data/store.json`) of everything ever
  collected, so the dated ones are safe to drop — the app looks identical after.
- InSight drives a real browser (to fetch data, and for `--window`), and browsers
  cache a *lot* — 526 MB on one machine. Close InSight first, or the profile
  still in use is skipped. Your SEDI login is kept, so no CAPTCHA to redo.
- Upgrading from an older version? Any leftover `.csv` files and `by_ticker`
  folder are no longer written or read. Delete them.

---

## Who can open it

InSight opens from its icon, or with the `insight` command. Its address changes each
time it starts, so a bookmark does not work. `insight --no-browser` prints a link
that works once.

Set a passphrase under **Settings ▸ Security** and InSight asks for it when it opens.
**🔒 Lock now** then appears beside the settings button. InSight also locks after 12 hours
without use, and once a week. When you first set the passphrase, it shows a **recovery key** once: write it
down.

- **Protects against:** other people using this computer, other devices on your network,
  other websites, and anyone who gets a copy of your saved passwords and keys, which are
  encrypted.
- **Does not protect against:** a harmful program already running under your account. Your
  records themselves (trades, notes, alarms) are not encrypted, so use your computer's own
  disk encryption too.
- **Forgot the passphrase?** Run `insight --reset-passphrase` in a terminal. Nothing is lost.
  On a computer without a keychain it also asks for the recovery key.
- **Keychain lost or replaced?** Run `insight --recovery-key` and type the recovery key.

---

## Good to know

- **Coverage** — Canadian and US listings only. A company listed elsewhere (ASX,
  LSE) has no source and shows an empty card.
- **Freshness** — numbers may lag the official source by a day or two. Good for
  spotting trends, not for split-second decisions.

---

*Developers:* build, architecture, and internals are in
**[DEVELOPER_README.md](DEVELOPER_README.md)**.
