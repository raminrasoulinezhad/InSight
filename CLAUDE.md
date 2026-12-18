# CLAUDE.md — InSight Project Guidelines

## Overview

**InSight** shows **insider stock transactions** for Canadian/US companies. A tiny
local HTTP server (`insight`) serves a single-page UI, backed by a Playwright
scraper (`insight-scrape`). Single-user and local — no accounts, no cloud, no paid
data services.

### Core features

- **Portfolio tab** (the first) — the family's own holdings from Questrade and
  Wealthsimple: totals, two donuts, a table of 13 columns, account ticks, reports. It
  shows an invented example until a login is added in **Settings ▸ Portfolio**.
- **Companies tab** — insider activity grouped per watchlist company.
- **Insiders tab** — the same data re-sliced by *person*, spanning every scraped
  company (watchlist or not). Served by `/api/insiders`; `/api/people` is kept as
  an alias for the old name.
- **Graph tab** — the insiders and stake holders with a bell, and the companies
  at least two of them meet on (a trade in the last two years, or a quarter-end
  holding). A higher shared count is drawn larger. A company only one of them
  touches is left off. Clicking a name opens that insider, holder, or company.
- **Stakes tab** — quarter-end holdings from SEC Form 13F for filers you add by
  name (a firm or a person, the same two kinds as an insider). A bell is the
  person alarm, and it fires when a later quarter changes the share count. The
  date in the alert is the quarter end, and the text says it is a holding, not
  a trade. Refresh and Fetch all page the SEC's 13F search and store every
  filer name for the latest quarter. Holdings are fetched only for a filer
  you add. A saved filer is refreshed the same way.
- **Cross-links + back-stack** — an insider name opens that insider, a company on
  their card opens that company; Back (and Alt+←) walks up to 10 states.
- **Two data sources, both official** — **SEDI** for Canadian companies and
  **SEC EDGAR** (Form 4s) for US ones, once a contact email is set (Settings ▸ Data sources, or `INSIGHT_SEC_CONTACT`). Both
  run from **↻ Fetch all**. See below. MarketBeat was removed in Dec 2026: it
  walled every run behind Cloudflare, and getting past that would be evasion.
  Its saved trades still show (`source: "marketbeat"`, untagged snapshots).
- **Person-first search** — **⛏ Find companies** on an insider's card (or
  `insight-scrape --insider FAMILY_NAME`) uses SEDI's cross-issuer insider search
  to list every company someone filed against, with **+ Add** on those missing
  from the watchlist. The only way to discover an untracked company; everything
  else here is company-first. Stores the person's trades in *every* company (the
  Insiders tab is ungated; the Companies tab still shows only the watchlist).
  Shares the refresh job slot, since both drive the one SEDI browser.
- **Interviews tab.** Paste a YouTube interview link; InSight reads the caption
  track and an LLM extracts what was said about each company, as short bullets
  tagged `[Speaker - Date]`. Companies already followed take their bullets into
  their notes; the rest sit under **Add suggested companies**, where one click
  adds the company *and* files the comments. Links queue in the background, apart
  from the refresh slot (no browser needed): paste one, press Enter, paste the
  next; one worker reads them in order. Needs a
  free LLM key (Settings, AI, or `.env.example`); without one the tab says so.
- **Watchlist** — add by name (TradingView resolver) / remove.
- **↻ Fetch all** — the only fetch button, one job: SEDI for the Canadian
  companies, then EDGAR, then a SEDI person search for every **followed insider** (anyone with a 🔔
  person alarm). Their trades are stored in every
  company they touch, and the companies off the watchlist become the **"not on
  your list"** box at the top of the Insiders tab, with + Add. Reuses anything
  fetched in the last hour, and a trade both sources report is shown once (SEDI's
  copy). The daily timer runs `insight-scrape --source edgar`.
- **Notes** — free-text per company (a bullet list in the UI), shown above that
  company's activity. User-authored; never touched by the scraper. A note with
  repeated bullets (same words, ignoring the `[Speaker - Date]` tag) shows **🧹 N
  repeated points**, which opens a diff of the note: nothing is removed unless its
  box is ticked. Pure UI (`noteRepeats`); saves through `/api/notes`. A note of
  8+ bullets also offers **✨ Summarize** (or Settings ▸ AI ▸ Review long notes,
  one company after another): `note_summary.py` asks the Interviews tab's engine
  for at most 8 bullets keeping insights, insider moves and each speaker's view,
  and flags any tag or number the note does not have (that bullet starts
  unticked). The user ticks what replaces the note. A replacing save sends
  `previous`: refused if the note changed meanwhile, and the old text is appended
  to `notes-replaced.jsonl` first. Interview bullets go through the same dialog
  before they are filed: **+ Add comments** / **+ Add company & comments** shows
  the note today plus each new bullet ticked (one repeating a line above starts
  unticked), with **✨ Summarize with the note** once the total reaches 8
  (`/api/interviews/preview`, then apply/add with the reviewed `text`).
- **Nicknames** — **✎ Nickname** on an insider's card stores the name you know
  them by (a holding company's owner), in `nicknames.json` keyed by the filed name.
  Shown beside the filed name, never instead of it, and found by search. Links,
  alarms and SEDI/EDGAR lookups still use the filed name.
- **History accumulation** — each scrape writes a dated snapshot; `store.py` folds
  them deduped into one store, so the window deepens over time. Defaults to the
  **last 2 weeks**; wider ranges are one click away.
- **Delisting hygiene** — tickers in `delisted.json` (found by the old
  MarketBeat scraper) are hidden from views. Nothing adds to it any more.
- **Alarms** — per-company / per-person, notifying by email (SMTP) or ntfy push,
  evaluated after each scrape. The **Alarms tab** lists what's watched (split
  Companies / Insiders); delivery setup lives in **Settings ▸ Notifications**.
- **Notifications tab** — what the last 10 fetches sent, by day, read from
  `notifications.log` (a gap of 15 min splits one fetch from the next). Each
  alert logs its trades' numbers; a price over 5x off the company's usual one
  (median buy/sell price over a year, `aggregate.usual_prices`) is flagged in the
  tab and called "as filed, looks wrong" in the alert itself.
- **One instance** — a second launch opens another window on the InSight already
  running (`instance.py`: an OS file lock, never "is the port free"). Never give each
  copy its own Chrome profile: that leaves two servers writing the same files.
- **Open at login** — optional per-user autostart entry (XDG desktop file /
  launchd agent / Startup shortcut) running `insight --window`, toggled in
  **Settings ▸ Startup**.
- **Themes** — ten palettes, shelved dark/light (Dark, Midnight, Terminal,
  Caramel, Chic | Light, Newsprint, Sage, Lemon, Canadian), in **Settings ▸
  Appearance**, stored server-side. **Match my system** follows
  `prefers-color-scheme` using the pick from each shelf.

## Technical stack

- **Env / deps:** `uv` (dependency-groups; `uv sync --group dev`).
- **Language:** Python ≥3.12, strict type hints on the pure core.
- **Scrapers:** Playwright + playwright-stealth for SEDI (headful, persistent
  profile; it is CAPTCHA-walled). EDGAR is plain HTTP.
- **UI:** `insight/webui/` (vanilla JS): `index.html`, `css/`, and one script per
  tab in `js/`, served by FastAPI + uvicorn (one worker, loopback). Plain scripts
  sharing one global scope, loaded in the order index.html lists. No build step,
  no frontend deps. Each tab registers itself in `VIEWS` (`js/core.js`): what it
  loads, how it renders, whether it uses the shared filter row.
- **The page runs only its own scripts** (the policy in `web/security.py`), so no
  inline script or `on…=` attribute works. It still builds HTML from strings:
  every value from a filing, a search, an AI or a note goes through `esc()`, and
  a link out through `extLink()`. `test_hostile_names…` checks every tab.
- **Storage:** plain JSON in a per-user app folder (`paths.py`). Each scrape writes
  a dated snapshot; `store.py` folds them **once** into a deduplicated `store.json`
  and thereafter reads only genuinely new snapshots, so startup never re-parses a
  pile that is mostly repetition. Deliberately **not** a database — in-memory
  caching beats SQLite at this scale; SQLite/FTS5 is the documented escalation path.

## Commands

```bash
uv run insight                 # serve + open browser
uv run insight --window        # chromeless desktop window
uv run insight-scrape          # SEC Form 4s for US companies (needs a contact email)
uv run insight-scrape --source sedi     # official SEDI; minimized browser
uv run insight-scrape --insider Sprott  # SEDI person search: which companies?
uv run python -m insight.interviews URL -o report.txt   # interviews, as a dry run
uv run insight-scrape --prune-snapshots      # drop folded snapshots, keep newest 2
uv run insight-scrape --prune-browser-cache  # clear Chromium caches (keeps cookies)

uv run pytest                  # everything, incl. the UI suite via a bridge
node --test tests/webui/*.test.mjs   # browser-UI tests alone (Node's runner, no npm deps)
uv run playwright install chromium   # once, for the end-to-end tests
uv run ruff check insight moneytor tests
uv run ruff format insight moneytor tests
uv run mypy insight moneytor   # strict on the core
```

Typically installed editable (`uv tool install --editable .`): UI edits show on
reload, Python edits need an app restart.

## Conventions & standards

- **Tooling lives in `pyproject.toml`** (ruff, pytest, coverage, mypy) — no
  standalone config files. Ruff line length 100; lint set E/F/I/UP/B/C4/SIM/RUF.
  Pre-commit runs ruff, license headers, and gitleaks.
- **Type checking:** the pure core (`models`, `aggregate`, `batch`, `issuers`,
  `scrape`, `paths`) is **mypy --strict clean**. Playwright/HTTP glue (`sedi`,
  `app`, `notify`) is relaxed via per-module overrides. Keep new pure logic strict.
- **`moneytor/` is a separate, stricter package:** all of it is mypy --strict and stays
  at 99% coverage (CI checks it on its own). Money is `Decimal`, never `float`. It must
  not import `insight`, and takes every path and the encryption from its caller.
- **The portfolio (`insight/portfolio/`) has its own rules.** Logins, tokens and choices
  are in the vault and the last balances in `portfolio/snapshot.enc`, all in the per-OS
  folder, never the records folder (it may be synced). Passwords and tokens can be written
  through the API, never read back. In private mode the *server* leaves amounts, share
  counts and income ranges out (`serialize.py`); a new field that shows money must do the
  same, and `test_private_mode_never_sends_an_amount` must cover it. Invented demo data is
  never saved and never shown beside a real login. Questrade's token works once: a new
  one must be saved before anything else can go wrong, so closing waits for it and ignores
  further signals. No test
  may reach a broker. The server sorts, searches and formats; `js/portfolio.js` only draws,
  so an amount never passes through a JavaScript float on its way to the screen.
- **License:** Apache-2.0. Every `.py`/`.sh` gets the SPDX header from
  `.license-header.txt` (inserted by pre-commit) — don't hand-edit. The `.mjs` UI
  tests carry the same header with `//` comments, applied by hand since the hook
  only covers `.py`/`.sh`.
- **Source-agnostic model:** everything normalizes to `InsiderTransaction`
  (`models.py`). A new source = a new module yielding these; nothing downstream
  changes. Non-default sources tag their snapshot filename
  (`insider_sedi_*.json`) so they merge without clobbering.
- **SEDI is deliberately not automatic.** It is bot-walled, so it runs headful with
  a persistent profile and may need a human to solve one CAPTCHA. The window is
  minimized on launch and un-minimizes itself when the wall goes up (CDP
  `Browser.setWindowBounds`, since no portable way exists to move someone else's
  window); `--sedi-window` opts out. A check on the *search* (a redirected form
  POST) needs `bypass_csp=True` to be shown at all, and `_search` retries once
  after it clears. A report SEDI cuts short (~500 rows, "more results than can
  be displayed") is fetched again in halves of the date window; after a full
  fetch, `sedi_history.json` lets later fetches ask only for the last month or so,
  with one search each (the stored `query`; "no results" there means a quiet
  month, not a wrong name). A check waiting on a person is announced in the app
  ("SEDI needs you"), a solvable puzzle is never reloaded under them, and a
  blocked company gets one fresh browser before it counts. Never wire it
  into the daily timer, and never delete the profile's cookies — that jar *is* the
  solved challenge.
- **When SEDI stops working, check the browser's identity first.** Chrome
  auto-updates; a hard-coded user agent naming an older version makes the browser
  contradict its own client hints, which Radware treats as a bot. SEDI launches
  with Chrome's real UA for that reason; never pin one there again. A block is
  raised as `BotBlocked`, never returned as zero rows: an empty result is cached
  as "no insider trades" and saved as the company's SEDI page. If the validator
  (`validate.perfdrive.com`) does not answer at all, the block is on Radware's
  side or this IP; only waiting or another network helps, and every retry makes
  it worse. Quick triage: open sedi.ca in the user's own Chrome and Firefox. In
  Oct 2026 their Chrome was walled while their Firefox worked, yet Playwright's
  Firefox was walled too (even with `navigator.webdriver` hidden), so switching
  the automated browser is not a fix by itself.
- **SEC EDGAR is polite by construction.** Every request carries
  `User-Agent: InSight personal research <INSIGHT_SEC_CONTACT>` (the SEC refuses
  anonymous clients with a 403) and one process-wide limiter holds all clients
  to 5 requests/second, half the SEC's ceiling. Filings never change, so each
  XML is cached for good under `cache/edgar/filings/`; reruns read only each
  company's filing list plus what is new. Only the non-derivative table is
  read, or every option exercise would appear twice. People are looked up
  family-name first ("Friedland Robert") and `pick_owner` never guesses between
  namesakes. The contact email is personal: Settings or `.env`, never the repo.
- **One regulator per company.** EDGAR fetches every US listing, plus any
  watchlist company listed elsewhere that the SEC lists under the same ticker
  and name *and* SEDI does not already cover (`edgar.sec_registrants`): US
  issuers that trade in Toronto, like Ivanhoe Electric, Ovintiv and McEwen,
  file only with the SEC. Where SEDI has data, SEDI keeps the company: dual
  filers (Waste Connections) report the same vesting events to both, worded and
  split too differently to match, so fetching both doubled them.
- **A SEDI "Buy"/"Sell" is a decision to trade.** Natures 22, 30, 47 and 70
  (takeover tender, payroll/DRIP plan, gift, writing a derivative) keep SEDI's
  wording and never alert; 16 (private placement) stays a Buy, since that is how
  financiers like Sprott buy. Saved rows from before are hidden by
  `drop_relabelled_sedi_rows` once a refetch relabels them.
- **Official records beat MarketBeat's saved rows.** `aggregate.drop_cross_source_twins`
  drops a MarketBeat row when SEDI or EDGAR has the same trade, and
  `drop_congress_trades` drops MarketBeat's US Congress rows (role "House (…)" /
  "Senate (…)"), which are not insiders. A company's first EDGAR fetch (two
  years at once) goes into the alarms' baselines, not out as alerts.
- **API keys never enter the repo.** They live in `.env` (gitignored, along with
  `.env.*`, excepting `.env.example`), and `.env.example` is the committed
  template holding placeholders only. `llm.py` routes one call across several
  free-tier keys: it estimates the call, drops routes with no headroom, takes the
  cheapest, and falls through on refusal. A 429 is a cooldown; a 402/404 disables
  that route for the run. Spend is tracked on disk so a daily budget survives a
  restart. Adding a provider is a config block, not code. Every answered call,
  and every `claude -p` turn (`claude_code.call`), also adds its tokens in/out to
  `token_usage.json` (`llm.count_tokens`), shown in Settings ▸ AI ▸ Token use.
  `tests/conftest.py` points that file at tmp for every test.
- **Secrets stay on this machine, encrypted; records may travel.** AI keys and the
  email password live in `secrets.enc` (`vault.py`, AES-256-GCM) in the per-OS
  folder; its key is in the OS keychain, or wrapped with the passphrase where there
  is none. Never add a plain-text fallback, and never make a new key while a file
  needs the old one. A locked vault raises `VaultLocked`: alerts then wait, unseen,
  for the next run. Keys in plain text from 0.4 are moved in at startup. `Secret`
  prints as `***`, and `errors.report` scrubs every secret the process has used.
  `tests/conftest.py` gives every test an in-memory keychain.
- **A SEDI company name only gets a ticker when the names match.** SEDI reports
  legal names; `resolve_tickers` looks each up and takes a Canadian listing only
  if `same_listing_name` agrees. Taking the first fuzzy hit filed Tourmaline's
  trades under ATH and West Red Lake's under a George Weston preferred share.
  Unmatched names (often renamed since filing) stay unresolved and are listed,
  never guessed. `align_to_watchlist` then gives a match the watchlist's exchange
  code (Blackrock Silver: TSE vs TSXV), or one company splits in two.
- **Interview extraction never writes without a click.** Captions mishear company
  names ("Kotekch" for CoTec), so the model corrects them, reports what it heard,
  and every corrected name is checked against `issuers.search_issuers`, which is
  the authority on the ticker (the model only guesses). Never put the watchlist in
  the prompt: offered as a spelling reference it snapped "Free Gold" onto
  Freehold Royalties, a *followed* company. Notes are appended, never replaced.
  Two passes: the first (JSON mode) must quote the transcript for every bullet,
  and a bullet whose quote is not there is dropped, which also drops board-bio
  names. The second gives every corrected or unsure name, in batches of 5, to a
  model with two tools (`llm.complete(tools=…)`): `search_insight_companies`
  (InSight's own filed issuers + watchlist, the closest 5 only, never the whole
  list) and `search_listings` (TradingView, Canadian/US stocks only). It may only
  pick a listing a search returned, and the pick must spell like what was heard
  (`sounds_like`, which stopped Dora→Royal Gold and Dara→Tudor Gold). OpenRouter
  runs with `require_parameters`, so JSON mode and tools reach only models that
  honour them; a 400/404 for those falls back to a plain call.
  Three engines, picked on the Interviews tab (saved in settings): **free**
  (the routes above), **claude** (the same two passes through the user's own
  `claude -p`, `claude_code.ClaudeCodeRouter`; tool calls are JSON replies
  answered with `--resume`) and **claude_agent** (one `claude -p` run allowed
  only its lookup command, `python -m insight.interviews lookup`, and
  WebSearch; `confirm_pick` re-checks every ticker it chose). Claude Code runs
  on the user's plan with `--setting-sources ""` and `--strict-mcp-config`, in
  InSight's cache folder; never `--bare`, which cannot read the login.
- **The watchlist is the source of truth for the Companies tab** (gated). The
  Insiders tab is intentionally *not* gated — it spans all scraped data. That
  asymmetry is why a cross-link from an insider to a company can land on nothing;
  the UI says so rather than showing an empty feed. Issuer buybacks are excluded
  from the Insiders tab (the "insider" is the company), so those rows don't link.
- **Tests are pure:** network/browser logic is isolated behind testable helpers
  (`_extract_tickers`, `_no_insider_page_kind`, `_row_to_record`, …). Test
  parsing/math/aggregation; don't unit-test the live fetch.
- **UI logic is tested too** (`tests/webui/`, Node's built-in runner — still no
  frontend deps). The harness evaluates the real `webui/js` files in a `node:vm`, so
  new pure UI logic (formatting, geometry, state machines) belongs there.
- **Anything needing a real browser** (keyboard, focus, computed styles, layout)
  goes in `tests/test_e2e_browser.py`. Keep it small — it is ~6× slower than the
  rest of the suite combined.
- **Every request passes `web/security.py:Guard`** (an outer wrapper, so a new route
  is covered without doing anything): foreign Origin/Host, body size, reply headers.
  Error text never reaches the page: `errors.report` logs the detail to `insight.log`
  and returns the exception's type and an id. A message meant for the person is a
  `UserError`.
- **Every request needs a session** except the few paths in `_OPEN`
  (`web/security.py`), so a new route is closed until named there. The launcher gets
  one with a 30-second, single-use ticket (`auth.py`); with a passphrase set the
  sign-in page asks too. The cookie alone opens nothing: other programs' servers on
  127.0.0.1 receive it, so data also needs the page's `X-InSight-Key`. Loopback only: never add a way to bind another address.
- **Only this app may call its API.** `Guard._foreign` answers 403 to a
  request whose `Origin` is another site or whose `Host` is not this machine:
  any page in the browser can POST to 127.0.0.1, and DNS rebinding can read it.
- **An unreadable JSON file is moved aside, never overwritten**
  (`*.unreadable-<time>`), and one that is there but cannot be opened raises. Every loader reads through `paths.read_json`, which
  does this (`store.py` has its own check): each saves its file back after a
  change, so reading a damaged file as empty would erase notes, alarms or
  holdings. Snapshots are pruned once folded, so a store rebuild would hold
  days, not years.
  And `evaluate_and_notify` does nothing when there are no records at all.
- **On-disk writes are concurrent:** routes are plain `def` and run in a thread pool,
  and the daily scrape is another process. Every file goes through `files.write_json` /
  `write_text` / `append` (one step, readable by this user only); a read-modify-write
  needs a lock around it as well (see `notes.py`). `files.try_lock` is the one
  cross-process lock. Never test a pid with `os.kill(pid, 0)`: on Windows that sends
  it Ctrl+C.

## Architecture (data flow)

```
insight-scrape ──> batch.scrape_many ──> sedi.SediScraper / edgar.EdgarScraper
                                                     │  models.InsiderTransaction
                                                     │
                          scrape.write_outputs ──> data/insider_<source>_YYYY-MM-DD.json
                                                     │
                                store.sync ──> data/store.json (deduped; folds only new)
                                                     │
          app (HTTP) ──> aggregate.load_view / load_insiders_view
                            │  reads the store (cached), filters delisted + the window
                            ▼
                      webui/  (Companies / Insiders tabs, client-side search)
```

## Layout

```
insight/
  app.py          the `insight` command: arguments, one instance, window or browser
  web/            the HTTP API, one route file per topic (companies, insiders, fetching,
                  interviews, alarms, stakes, settings, portfolio, pages) + security.py, server.py
  refresh.py      what Fetch all and Find companies do, in a background thread
  jobs.py         the one browser-fetch slot and its progress
  interview_jobs.py  the interview queue; filing bullets into notes
  window.py       finding Chrome, the app window, its profile
  files.py        the one way to write a file, and the cross-process lock
  errors.py       what the page is told when something breaks; insight.log
  scrape.py       insight-scrape CLI (targets, output, --source, --insider, prunes)
  batch.py        one scraper over many companies: cache, block streaks, progress
  sedi.py         SEDI scraper (headful, persistent profile, saved report pages)
  edgar.py        SEC EDGAR client + Form 4 parser (US companies and people; no browser)
  finds.py        what followed insiders trade; the Insiders tab's "not on your list" box
  stakes.py       SEC 13F quarter-end holdings for filers added by name (Stakes tab)
  storage.py      choose where the records live, and move them there safely
  store.py        dated snapshots -> one deduplicated store, folded incrementally
  aggregate.py    records -> company/insider views (+ in-memory access cache)
  notes.py        per-company user notes (EXCH:TICKER -> text) + insider nicknames
  note_summary.py a long note -> a shorter suggestion, each bullet checked against it
  settings.py     theme preferences; separate from notify.json
  profiles.py     Chromium cache caps + pruning (keeps cookies/CAPTCHA)
  autostart.py    per-user 'open at login' entry, per OS convention
  instance.py     one running app per user: OS file lock + the address later launches open
  issuers.py      name -> issuer resolver (TradingView) + watchlist add/remove
  interviews.py   YouTube transcript -> per-company bullets, matched to the watchlist
  auth.py         who gets in: sessions, launcher tickets, the passphrase
  vault.py        passwords and keys, encrypted; the key is in the OS keychain
  portfolio/      the family's portfolio over `moneytor`: logins.py (in the vault),
                  service.py (its data, refresh and sign-in code), serialize.py (what the
                  page gets), import_old.py (`insight --import-moneytor FOLDER`)
  ai.py           which LLM keys are on; keys typed in Settings go in the vault
  claude_code.py  the user's `claude` CLI as an interview engine (passes or one agent run)
  llm.py          routes one LLM call across the keys Settings (or .env) has turned on
  notify.py       alarms + notifications (email/ntfy), evaluated after each scrape
  models.py       InsiderTransaction schema + parsing helpers
  paths.py        per-user data/config/cache dirs (cross-platform)
  webui/          the single-page UI: index.html, css/, js/ (one file per tab)
moneytor/         the portfolio engine; imports nothing of `insight` (a test checks)
  domain/ aggregation/ fx/ tax/   accounts, holdings, Decimal money, USD<->CAD, tax fit
  connectors/     Questrade and Wealthsimple, behind one protocol; the app supplies
                  where tokens are kept (`TokenStore`)
  service.py      log in and fetch everyone's accounts; the demo portfolio
  persistence/    last portfolio (encrypted by the functions the app passes in), choices
  presentation/   rows, donut slices, sorting, search and tax text for the page
  reporting/      the portfolio as Markdown or PDF
  config/         reads an old MoneyTor `.env`, for importing it once
tests/            pytest + tests/webui/ (Node) + test_e2e_browser.py (Playwright)
```

See `DEVELOPER_README.md` for deeper docs (data sources, scheduling, delisting,
caching, storage).

## Themes

A theme is a `[data-theme="id"]` block re-declaring every CSS variable — nothing
else in the stylesheet knows which is active, and **no colour may be hardcoded
outside a theme block** (a literal can't be re-themed). Adding one means three
edits that must agree: the block in `webui/css/themes.css`, the `THEMES` array in
`webui/js/settings.js`, and `THEMES` in `insight/settings.py`. Tests enforce all three,
plus that every theme declares the complete variable set — a missing variable
silently inherits Dark's value — and WCAG contrast on text, accents and buy/sell.
