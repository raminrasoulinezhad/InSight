<p align="center">
  <img src="assets/logo.png" alt="InSight — Uncovering Insider Intelligence" width="360" />
</p>

# InSight — developer guide

Collects **insider transactions** (individuals, officers, directors, and the
**issuer itself**) for a watchlist of Canadian and US stocks, normalizes them
into one schema, and folds dated snapshots into a single deduplicated store.

- **`insight`** — local HTTP server + single-page UI.
- **`insight-scrape`** — the collector (Playwright).
- Single-user, local, no database, no cloud, no paid feed.

User-facing docs live in **[README.md](README.md)**.

---

## Quick start

```bash
# 1. install uv — https://docs.astral.sh/uv/getting-started/install/
# 2. install InSight
uv tool install .                  # or: uv tool install git+https://github.com/<you>/InSight
# 3. one-time: the Chromium the scraper drives (~150 MB)
uv tool run --from playwright playwright install chromium
```

Run from a checkout without installing:

```bash
uv run insight --no-browser
uv run insight-scrape --tickers TSE:FNV
```

Typically installed editable (`uv tool install --editable .`): UI edits show on
reload, Python edits need an app restart.

---

## Data sources

Both normalize to `InsiderTransaction`, and both merge into the same deduplicated
view. Snapshots are tagged by source (`insider_sedi_*.json`) so neither clobbers
the other.

SEDI (`sedi.py`) covers every Canadian filing, TSXV/CSE micro-caps included.
SEC EDGAR (`edgar.py`) covers US Form 4s. Both run through `batch.scrape_many`
(per-company cache, block streaks, progress).

**MarketBeat was removed in Dec 2026.** From early December every run hit its
Cloudflare wall (HTTP 403 even for a plain page fetch), and getting past that
would mean evading its bot protection. The rows it saved stay: untagged
snapshots `insider_YYYY-MM-DD.json` with `source: "marketbeat"`, still shown,
still deduped against SEDI/EDGAR (`drop_cross_source_twins`) and stripped of US
Congress rows (`drop_congress_trades`). `delisted.json`, which only MarketBeat
filled, is still read to hide those tickers.

### Why SEDI can't be the default

SEDI sits behind ShieldSquare / PerfDrive, which serves an **hCaptcha** to
automated and datacenter-IP traffic. Headless *and* stealthed headful requests
get challenged (verified: `navigator.webdriver=false` + `playwright-stealth`
still got captcha'd from a VPS IP).

The workaround is not to defeat the wall but to **solve it once by hand**:

- Runs headful with a **persistent profile** (`paths.sedi_profile_dir()`), so the
  session cookie survives between runs.
- The window is **minimized on launch** and un-minimizes itself the moment the
  wall goes up, then hides again once you have solved it. See below.
- If the wall is up and nobody can solve it, the fetch raises `BotBlocked` and the
  batch falls back to cache.
- Canada-only: non-Canadian targets are filtered out by `is_canadian`, which
  goes by the exchange when it is a known one and only falls back to the
  entry's country for an unknown exchange (nine US and Australian companies on
  one watchlist carried country "CA" and were searched on every run).
- **A bot check on the search itself is seen through.** When SEDI re-checks a
  visitor it answers the search (a form POST) with a redirect to its check,
  and the page's CSP (`form-action 'self'`) stopped Chrome following it: the
  page sat on the form, nothing appeared on screen, and runs ended "blocked 3
  times in a row". The SEDI browser now launches with `bypass_csp=True`, so the
  check page loads (the window comes up if it needs a human), and `_search`
  runs the search again once the check clears. Only a second hold is a block.
- **SEDI cuts a report off near 500 rows**, and says so: "Your search returned
  more results than can be displayed". 36 of 163 companies came back with
  exactly 501 trades, silently missing part of the two years; CNQ had 15
  insiders instead of 37. `_split_fetch` halves the date window while the
  report is cut short (disjoint halves, so nothing repeats, up to six levels).
  CNQ: 501 trades became 1,810.
- **After a company's first full fetch, only what is new.** The store keeps
  every trade already fetched, so `sedi_history.json` records, per company, the
  SEDI date its history is complete up to, and the next fetch asks only from a
  month before that (`_OVERLAP_DAYS`, for late filings): CNQ's follow-up was 19
  trades in 11 s instead of two years. Nothing waits a fixed time after a
  SEDI page: the company search and the insider search both poll until the
  next control is on screen (the form, the value box, the results, or the
  report), or until the bot check is, and there is no gap before the next
  company (`SEDI_PAUSE_S` is 0). A blank page mid-navigation does not count
  as ready. A fetch still cut short at the smallest
  window is not recorded, so it is tried in full again. The person search always
  asks for the whole window, since its summary feeds the suggestions.
  `insight-scrape --source sedi --force` ignores the history.
- **A follow-up fetch is one search.** SEDI answers "no results" both for a
  name it does not know and for a known company with no trades in the dates
  asked, and reading a quiet month as a wrong name cost up to five searches per
  company. `sedi_history.json` now holds, per company, `until`, `full` (the last
  full fetch) and `query` (the text SEDI matched); a follow-up searches that text
  (or the plain name) once and takes "no results" as "nothing new". Every
  `_FULL_REFRESH_DAYS` (90) a company gets a full fetch again, with name
  variants, which re-learns `query`.
- **When the check waits on a person** (`_clear_wall_or_raise`): the app's status
  line says "SEDI needs you: solve the 'I am not a robot' check in the SEDI
  browser window" (`on_notice`, shown flagged in the header); a solvable puzzle
  (hCaptcha) is never reloaded under the person solving it (reloads are only for
  a bare block page); a timeout saves `sedi-debug/wall_timeout_*` so the cause is
  on disk; and a company blocked that way gets one fresh browser session before
  it counts (`_with_one_fresh_start`). On 2026-10-27 a stuck first session
  blocked three companies while a fresh session minutes later ran nine searches.
- **SEDI's "starts with" is literal**, and names are often worded differently:
  the watchlist's "Metalla Royalty & Streaming" is SEDI's "Metalla Royalty and
  Streaming Ltd.", "Alimentation-Couche Tard" is "Alimentation Couche-Tard".
  `issuer_queries` drops brackets and "formerly ..." text, then, only while a
  search finds nothing, retries with "&"/"and" swapped, the first two words, and
  the first word (6+ letters). After a retry the picker takes only a row whose
  name matches (`pick_issuer_row`, strict), never the first stranger listed, and
  `_same_issuer` treats wording differences as one company so rows keep their
  ticker. This recovered Metalla, Peyto, Couche-Tard, Cardinal, International
  Petroleum, Fireweed, Cerro de Pasco and Carolina Rush (Oct 2026).
- Each fetched report page is saved to `paths.sedi_pages_dir()`. The UI shows a
  **⛏ SEDI report** link on companies that have one, served by `/api/sedi-page`
  with a `<base>` injected so sedi.ca's relative CSS/images resolve.

Because a human may be needed, SEDI only runs when asked: the app's **↻ Fetch
all** button or an explicit `--source sedi`, never the daily timer.

#### One button for both sources

**↻ Fetch all** (`POST /api/refresh?source=all`) runs one job: SEDI for the
Canadian companies, then EDGAR, then a SEDI person search for every followed
insider (see below). EDGAR waits for SEDI because it skips companies SEDI
already covers and has to see this run's snapshot. The page shows one row per
stage (SEDI, SEC EDGAR, followed insiders) for the whole job, so a stage that
has not started yet reads as waiting rather than as a frozen bar. A bot-check
notice replaces SEDI's count and is flagged in the header. Each phase writes
its own snapshot, so a later failure keeps what the earlier phases saved.

Nothing is fetched twice:

- One job slot; a second press while a fetch runs is refused (409).
- Anything fetched successfully in the last hour (`_FRESH_HOURS`) is reused, so
  pressing again after a partial failure only retries what failed (failures are
  never cached).
- A trade both sources report is kept once, SEDI's copy
  (`aggregate.drop_cross_source_twins`, keyed on company, date, first and last
  name, share count and direction). That removed 485 doubled rows.

The run ends with one clause per source ("SEDI stopped after 1 of 107: …;
SEC EDGAR: 3 fetched"); a message reporting a failure stays on screen.

#### Followed insiders

A followed insider is anyone with a 🔔 person alarm (`notify.followed_insiders`).
The third phase (`app._people_phase`) runs `fetch_insider` for each, resolves
tickers, aligns them to the watchlist, and stores the trades in a
`insider_sedi_people_<date>.json` snapshot: every company they touch, watchlist
or not. Per insider, `finds.summarize` saves what was found to
`insider_finds.json`; `finds.suggestions` turns that into the Insiders tab's
"not on your list" box (`GET /api/insider-finds`), most recently active first,
naming who trades each company. Companies that could not be matched to a listing
are listed by name under it.

The first search for someone brings in trades the alarm never watched, so
`notify.absorb_into_baselines` marks them seen: they are new to the app, not
news. Measured on 9 followed insiders: ~90 s, 103 companies, 42 to suggest.

#### Keeping the window out of the way

A scrape is minutes of browsing that needs a human for maybe ten seconds of it,
so the window should not own the screen for the other 99%.

- **Chrome minimizes itself** over CDP (`Browser.setWindowBounds`,
  `windowState: minimized`) rather than the desktop being asked to minimize
  Chrome. There is no portable way to move another program's window: X11 needs
  `wmctrl`/`xdotool` installed, Wayland forbids it outright, and macOS and
  Windows each want their own API. Chrome moving its own window works the same
  everywhere.
- **Clicks are dispatched, not synthesized, while the window is hidden**
  (`_click`). Chrome restores a minimized window the moment it receives an
  Input-domain event, and the scrape clicks up to twice per company, so the
  window jumped to the front over and over for a whole batch.
  `dispatch_event("click")` never touches that domain, and was verified live to
  still follow an `<a href>` and still submit the form with the window staying
  minimized. `select_option`, `fill`, `press`, `screenshot` and `evaluate` were
  measured too: none of them raise the window, so clicks are the only thing that
  needs this. Under `--sedi-window` (or headless, where there is no window) the
  real click is used, being the more faithful input.
- `_clear_wall_or_raise` calls `show_window()` before it starts waiting —
  without that the scrape would sit four minutes on a CAPTCHA nobody can see,
  then fail. `hide_window()` runs again once the wall clears.
- Three launch flags come with it: `--disable-background-timer-throttling`,
  `--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding`.
  Chrome throttles background timers to about one tick a minute, and both
  Radware's challenge and SEDI's own scripts are timer-driven — minimizing
  without these would trade a window in the way for a scrape that crawls.
- All of it is best-effort (`contextlib.suppress`): a desktop that refuses the
  request is a cosmetic problem, not a reason to lose the scrape.
- `--sedi-window` leaves it on screen. It still un-minimizes for a CAPTCHA
  either way, since only hiding is optional.

`sedi.py` is split into pure, unit-tested parsing
(`_parse_report_rows`, `_report_row_to_record`, `_transaction_type`,
`_parse_sedi_date`), plus browser glue whose selectors are best-effort — SEDI is
a legacy Struts app. Run with `--capture-dir` to dump live HTML when a selector
needs adjusting.

### Searching by person (`--insider`)

Everything else here is company-first, which leaves a real blind spot: you can
only see an insider because a company they traded in was scraped, so **a person
trading somewhere off your watchlist is invisible** — there is no signal to act
on. SEDI's form is the one place that signal exists:

```
SELECT_TYPE  5 = Insider family name    8 = Issuer name
```

```bash
insight-scrape --insider Sprott
```

It prints every issuer that person has filed against, marks which are missing
from your watchlist, and stops:

```
TSE:ATH      Athabasca Oil Corporation      2 txns  latest=2026-06-03  [on watchlist]
TSXV:WRLG    West Red Lake Gold Mines Ltd.  1 txns  latest=2026-06-05  [NOT on watchlist]
?            Obscure Venture Explorations   1 txns  latest=2026-06-06  [ticker unresolved]
```

Four things worth knowing:

- **One parser reads both reports.** An issuer search groups by insider; an
  insider search groups by issuer. `_parse_report_rows` tracks all three header
  labels, taking the passed-in company only as a *fallback*.
- **No ticker is ever invented.** SEDI reports legal names, not tickers, so once
  the grid moves to another company the passed-in exchange/ticker are cleared
  rather than carried. Stamping company A's ticker on company B's trades would
  silently corrupt the store. `_same_issuer` allows for SEDI's longer legal name
  ("Athabasca Oil Corporation" vs. a watchlist's "Athabasca Oil").
- **`resolve_tickers` fills them in afterwards**, via the same resolver the "Add
  a company by name" box uses, one lookup per distinct name. Canadian listings
  only — a same-named US issuer is a different company — and only when the
  listing's name matches (`same_listing_name`): the search ranks loosely, and the
  first Canadian hit for "Tourmaline Oil Corp." was Athabasca Oil. Names it can't
  match are **reported, not dropped**: often renamed companies (SEDI keeps the
  filing-time name), or the obscure venture companies this feature exists to
  surface.
- **Its records are stored**, in a `insider_sedi_people_<date>.json` snapshot.
  This was once avoided because a person-shaped slice makes a company look like
  it has one insider. That only matters for a company on the Companies tab, which
  is gated to the watchlist, and a watchlist company is fetched in full anyway.
  For the rest, the slice is exactly what the Insiders tab should show. A
  just-added company shows only the followed insider's trades until the next
  Fetch all fills it in.
- **Names are turned into the right search.** The app shows "Eric Sprott"; SEDI
  searches family names ("Sprott") and files "Sprott, Eric", so the full name
  found nobody (⛏ Find companies never worked before Oct 2026). `insider_query`
  picks family-name search for people and company-name search (`SELECT_TYPE=4`)
  for organisations ("Nemesia S.a.r.l."). `pick_insider_row` then requires the
  family *and* given name to match (nicknames allowed: Mike for Michael), breaks
  ties with companies already seen, and never falls back to the first row: a
  "Rose" search lists 29 people.

Confirmed against live pages in Oct 2026 (Eric Sprott: 477 trades across 69
companies in 11 s).

**In the app**, the same search sits behind **⛏ Find companies** on any
individual's card in the Insiders tab, and the results dialog puts **+ Add** on
each company not already on the watchlist.

- `POST /api/insider-search {name}` starts it; `GET /api/insider-search` returns
  the last result. Progress comes from the existing `/api/refresh/status`.
- **It shares the refresh job slot** rather than getting its own. Both drive the
  one visible SEDI browser against one profile, so two at once would fight over
  the session — and sharing means the existing "a job is running" handling
  (disabled buttons, progress bar, polling) covers it for nothing. Starting one
  while a refresh runs is a 409.
- The result is served on its own route, not folded into the job status, so a
  reload after the job ends can still show it.
- The button shows for institutions too: an organisation is searched through
  SEDI's "Insider company name" field (`insider_query`), not the family name.

### SEC EDGAR, the US record (`edgar.py`)

What SEDI is to Canada, EDGAR is to the US, and far easier: every insider trade
is a Form 4 filed as XML on a free API with no account, key, CAPTCHA or bot
wall. The evaluation is in
[`docs/us-insider-data-research.md`](docs/us-insider-data-research.md).

- **Identity and pace.** The SEC refuses anonymous clients (403), so every
  request names `InSight personal research <INSIGHT_SEC_CONTACT>`. One limiter
  shared by every client in the process holds them to 5 requests/second (the
  ceiling is 10); a 429 or 5xx backs off and retries, anything else raises.
- **Company first** (`EdgarScraper.fetch`, behind `scrape_many(source="edgar")`):
  ticker to CIK from `company_tickers_exchange.json` (cached a day), the
  company's filing list from `data.sec.gov/submissions`, then each Form 4/5's
  XML. Records are stamped with the watchlist's exchange, ticker and name.
- **Person first** (`EdgarScraper.fetch_insider`): EDGAR's own name lookup
  (`efts.sec.gov/LATEST/search-index`, what its search box uses), typed family
  name first, since it needs every word and files "FRIEDLAND ROBERT M".
  `pick_owner` requires family and given name, uses the middle initial to split
  namesakes, and returns no one rather than guess.
- **Cached for good.** A filing never changes, so its XML is kept under
  `cache/edgar/filings/`; a rerun reads each filing list and fetches only what
  is new. First fetch of 14 companies: ~1,100 trades in ~3 minutes.
- **Only the non-derivative table.** It already shows an exercise as shares
  acquired; reading the derivative table too would show it twice.
- **Names read like the rest of the app.** "SPROTT ERIC" becomes "Eric Sprott",
  so the cross-source twin rule and person alarms line up with SEDI. Codes map to words the alarm rules understand (`F` is "Tax withholding
  on vesting" and, like grants and exercises, never alerts).

EDGAR also takes a watchlist company listed **outside** the US when the SEC
lists the same ticker under the same name and SEDI has nothing for it
(`sec_registrants`). Those are US issuers that trade in Toronto (Ivanhoe
Electric, Ovintiv, McEwen): their insiders file only with the SEC. A company SEDI
already covers stays SEDI's alone, because dual filers report the same vesting
events to both regulators in shapes too different to match (Waste Connections:
258 EDGAR rows next to 481 SEDI rows, mostly the same exercises and withholdings).
SEDI and EDGAR copies that *do* match are kept once, SEDI first
(`aggregate._SOURCE_RANK`).

Without a contact, US companies are not fetched and the summary says EDGAR was
skipped.
A company's first EDGAR fetch is folded into the alarms' baselines
(`edgar.never_fetched` + `notify.absorb_into_baselines`), so two years of
filings do not arrive as one wall of alerts. Foreign private issuers (BHP, Rio
Tinto) file no Form 4s at all; BioHarvest is Canadian, so SEDI is its source.

### Blocked alternatives

- **canadianinsider.com**, **insidertracking.com** — Cloudflare (HTTP 403).
- Paid aggregators and the CSA bulk license were researched in
  [`docs/canadian-insider-data-research.md`](docs/canadian-insider-data-research.md).
  Bottom line: no free, official, person-searchable bulk feed exists.

**Terms of use:** SEDI's terms bar automated collection. For production, prefer a licensed feed.

## LLM routing (`llm.py`)

Several free-tier keys from different companies, each capped differently. No one
of them is "best": the right route depends on how big *this* call is and what has
already been spent today. So the caller states the job and the router decides.

- **Estimate first.** Every limit that matters (context, input tokens/min, daily
  budget) is checked against a number only knowable in advance, so the prompt and
  the expected reply are sized before sending. ~4 chars/token, erring high:
  guessing high picks a roomier route, guessing low gets a 400 mid-batch.
- **Then choose.** Routes that cannot fit the call or have no headroom are
  dropped, and the cheapest survivor by `PRIORITY` wins.
- **Then fall through.** A 429 puts that route on a cooldown (honouring
  `Retry-After`) and moves on. A 401/402/403/404 disables it for the run: an
  unpaid account or an invisible model will not fix itself, and retrying costs a
  round trip on every later call. A 5xx or transport error is a short cooldown.
- **Spend is on disk** (`llm_usage.json` in the app data folder), because a daily
  budget that resets with the process is not a budget.
- Every provider here speaks OpenAI-compatible `/chat/completions`, so one client
  covers them and a new provider is a config line, not code.

Configuration lives in `.env` (gitignored) and is documented field by field in
**`.env.example`** (committed, placeholders only). A key is written once at the
top and referenced as `${NAME}` by each of its routes, so it appears exactly
once. A limit left blank is *not* enforced locally; the provider's 429 is the
backstop.

**Keys never enter the repo.** `.gitignore` covers `.env` and `.env.*` with an
exception for `.env.example`, gitleaks runs in pre-commit, and
`tests/test_llm.py` asserts the example file holds no key-shaped strings.

### Interview extraction (`interviews.py`)

Fetches a video's caption track, asks the pool which companies were discussed and
what was said, and matches those against the watchlist.

```bash
uv run python -m insight.interviews <youtube-url> [...] -o interview-report.txt
```

The CLI writes a `.txt` and stops; the **Interviews tab** is the same pipeline
with somewhere to put the result. Three things the live runs taught, all now
covered by tests:

- **Names must match on whole words, anchored at the front.** Substring matching
  paired "Royal Gold" with "Elemental Royalty" and "Silver Mines" with "West Red
  Lake Gold Mines". And only *legal* suffixes may be stripped: in this sector the
  commodity word is part of the identity, so removing it leaves a bare "mines".
- **An example in a prompt is an instruction.** Attributing bullets with the
  sample text `"Rule: ..."` made the model label a completely different speaker
  "Rule". Examples now carry no name.
- **Giving the model the watchlist made it snap onto the watchlist.** Offered as
  a spelling reference, it turned "Free Gold" (Freegold Ventures) into Freehold
  Royalties, which is a *followed* company: a wrong note on a name the user
  actually holds. The watchlist is no longer in the prompt. Correction works
  without it, from the model's own knowledge plus context: "Kotekch" resolves to
  CoTec Holdings, "wheat and precious" to Wheaton Precious Metals.

Names the model corrects are then checked against `issuers.search_issuers`, the
same lookup behind "Add a company by name". That search is the authority on the
ticker, and it has to be: the model offered CTEK for CoTec, which is really CTH.
A company that resolves to nothing is shown as such rather than being offered
for adding, and `heard_as` keeps the transcript's spelling on screen so a wrong
correction is visible rather than buried.

### The Interviews tab

Shaped like the Companies tab: one card per interview, with what was found
inside it.

- `POST /api/interviews {url}` runs one, on the **shared refresh job slot** (as
  the SEDI insider search does), so the one progress bar stays honest.
- A company **already on the watchlist** gets *+ Add comments to notes*.
- One that is **not** lives in its own **Add suggested companies** box, and its
  button opens a dialog showing the exact bullets that would be written before
  anything is added. `POST /api/interviews/add` puts it on the watchlist and
  files the comments in one call, because the two halves are useless apart.
- Bullets are **appended, never replacing**: the notes are the user's own
  writing, and an interview is one more voice in them rather than the last word.
  Re-applying does not duplicate them, and `applied` is stored so the UI stops
  offering.
- Every bullet is prefixed `[Speaker - Date]`, e.g. `[Rick Rule - Aug 13 2026]`.
  Without the name a note reads as InSight's own view a month later; without the
  date the opinion cannot be weighed at all, since "cheap" in a different market
  is a different claim. The date is the **video's** publication date, read from
  the watch page (oEmbed does not carry it, and it sits ~700 KB in, so the page
  is read whole). An unknown date is left off rather than filled with the run
  date, which would quietly date the opinion to whenever it happened to be read.
  The whole prefix is frozen into storage at extraction time, so what the user
  approves is what gets written even if the prompt changes underneath.


The original plan, with the live feasibility numbers, is kept in
[`docs/youtube-interview-analysis.md`](docs/youtube-interview-analysis.md).

---

## The scraper CLI

```bash
insight-scrape                              # US companies, via SEC EDGAR
insight-scrape --tickers NYSE:AEO           # ad-hoc (EXCHANGE:TICKER)
insight-scrape --source sedi                # official SEDI, opens a browser
```

| Flag | Effect |
|---|---|
| `--config` / `--outdir` | Override the watchlist / output dir (default: app folder) |
| `--source {edgar,sedi}` | Data source (default `edgar`) |
| `--insider FAMILY_NAME` | Search SEDI by person, report their companies, exit |
| `--sedi-months N` | SEDI lookback, months back from today (default 24) |
| `--capture-dir DIR` | (sedi) dump each page's HTML + screenshot for debugging |
| `--sedi-window` | (sedi) leave the window on screen instead of minimizing it |
| `--max-age H` | Reuse cache younger than H hours (default 12) |
| `--force` / `--no-cache` | Ignore the cache / don't read or write it |
| `--keep-snapshots N` | Snapshots to keep after the auto-prune (default 2) |
| `--prune-snapshots [N]` | Reclaim disk now, no scrape (default keep 2) |
| `--prune-browser-cache` | Clear the Chromium caches, keep cookies |

Each company is cached as one JSON per issuer under `cache/`; a re-run only
launches the browser if something actually needs fetching. The app's **↻ Fetch
all** reuses anything fetched in the last hour.

### Run it daily

Freshness of 1–2 days is plenty, and running regularly is what deepens the
history window (each scrape only captures the source's most recent page).

**Linux — systemd user timer.** `Persistent=true` catches up after the machine
was off. For a headless box also `sudo loginctl enable-linger $USER`.

`~/.config/systemd/user/insight-scrape.service`:

```ini
[Unit]
Description=InSight daily insider-transaction scrape

[Service]
Type=oneshot
ExecStart=%h/.local/bin/insight-scrape --source edgar
TimeoutStartSec=1800
```

`~/.config/systemd/user/insight-scrape.timer`:

```ini
[Unit]
Description=Run the InSight scrape once per day

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now insight-scrape.timer   # install + start
systemctl --user list-timers insight-scrape.timer    # next run
journalctl --user -u insight-scrape.service -n 30    # last run's log
```

**Linux/macOS — cron** (use the absolute path from `which insight-scrape`):

```cron
30 6 * * *  ~/.local/bin/insight-scrape >> ~/.local/share/InSight/cron.log 2>&1
```

**Windows** — a daily Task Scheduler task running `insight-scrape` (path from
`where insight-scrape`).

---

## Storage

Everything lives in a per-user app folder, created on first run — nothing depends
on the repo location:

| OS | app folder |
|---|---|
| Linux | `${XDG_DATA_HOME:-~/.local/share}/InSight` |
| macOS | `~/Library/Application Support/InSight` |
| Windows | `%LOCALAPPDATA%\InSight` |

```
data/insider_YYYY-MM-DD.json        a run's snapshot (source-agnostic schema)
data/insider_sedi_YYYY-MM-DD.json   …from SEDI
data/store.json                     the deduplicated fold of every snapshot
```

Only JSON is written. Earlier versions also emitted a flat `.csv` and a
`by_ticker/` of per-company CSVs; nothing read them back, and since every run
restates the same rows they grew ~5 MB and ~130 files per scrape (305 MB across
7,000+ files in a real folder). Delete leftovers by hand. For a spreadsheet
export, read `store.json` — it is the deduplicated union of everything.

### The consolidated store (`store.py`)

Every scrape *restates* history rather than appending, so the snapshot pile is
dominated by repetition: a real 57-snapshot folder of 357 MB deduplicated to
31,032 records. Re-merging that cost 2.4 s on every cold start, and again after
each scrape.

So snapshots are folded once, oldest → newest, into a store carrying a manifest
of what it has already absorbed:

```json
{"version": 1,
 "folded": {"insider_2026-06-30.json": [mtime_ns, size]},
 "records": ["…deduplicated records…"]}
```

- `store.sync()` parses only snapshots whose name+mtime+size are missing from the
  manifest — a fresh scrape costs one small file, not the whole history.
  **Cold start 2.44 s → 0.10 s.**
- Newest scrape wins on an identical-transaction collision.
- It's a derived cache: delete it and it rebuilds.
- The manifest also *is* the history — it remembers every snapshot ever folded,
  so `history_files` and the newest data date stay correct once the originals are
  gone.

### Reclaiming disk

**Snapshots prune themselves.** Every scrape folds the new snapshot in and drops
the copies it made redundant, keeping the newest `--keep-snapshots N` (default 2).
Deliberately automatic: snapshots restate each other, so left alone they grow
unnoticed, and a cleanup command nobody discovers is the same as no cleanup. It
also leaves the store warm for the next cold start. Pass a large N to keep
everything.

```bash
insight-scrape --prune-snapshots      # keep the newest 2
insight-scrape --prune-snapshots 10   # keep the newest 10
```

This re-syncs and re-reads the store *before* deleting, and only removes files the
manifest proves were absorbed. It touches `insider_*.json` only — the store itself
is never a prune candidate.

### Browser profiles (`profiles.py`)

InSight drives Chromium twice — a persistent profile for SEDI (so a solved
challenge survives) and another for the `--window` app. Both accumulate
browser-sized caches: 362 MB and 164 MB on a real install, against 49 MB of
actual insider data. Nobody would guess that's where their disk went.

- Both launch with a capped disk cache. The app window also passes
  `--disable-component-update` — it only shows a local page, so it has no use for
  the ML model stores, TTS engine and Safe Browsing lists Chromium downloads
  (~110 MB). The scraper keeps them on: it faces a bot wall and should look like a
  normal browser.
- `prune_profile` removes only entries on an explicit `DISPOSABLE` allowlist, all
  caches Chromium regenerates. An allowlist rather than a denylist so a future
  Chromium directory holding real state isn't swept up by accident.
- **Session state is never touched** — for the SEDI profile the cookie jar *is*
  the solved CAPTCHA.
- Cleanup also runs by itself after a SEDI scrape and when the `--window` app
  closes — both points where that browser has definitely exited.
- A profile a browser still has open is detected via Chromium's `SingletonLock` (a
  symlink naming the live pid; on Windows, the `lockfile` it holds open) and
  skipped; a lock naming a dead pid is a crash leftover and ignored. The check
  errs toward "in use": skipping a cleanup costs disk, a wrong guess costs a
  broken session.

### Delisted companies

When a fetch finds a ticker's insider page gone — the URL redirects to
`…/stocks/<EXCH>/<TICKER>/` with no `insider-trades` subpage, as after an
acquisition — the scraper raises `CompanyDelisted`, deletes that company's cache,
and records `EXCH:TICKER` in `delisted.json`.

- Both views filter those out, so stale activity for acquired names stops showing.
- Snapshots are left intact — nothing is destroyed.
- **Self-healing:** if the data ever returns, the next scrape un-flags it.
- A ticker redirecting to the bare `…/stocks/<EXCH>/` list is "no data", not
  delisted.

---

## Performance

**Access is cached.** Search is the app's main job, and rebuilding a view means
re-reading and re-aggregating everything. `aggregate` memoizes the merged records
and built views, keyed by a cheap signature (each snapshot's mtime+size, plus the
watchlist and delisted files).

- A rebuild happens only when the data actually changes (scrape, add/remove,
  delist); otherwise access is a dict lookup — ~1000× faster on a large history
  (≈2 s → a few ms over 300 snapshots).
- The consolidated store makes the *miss* cheap too, so the first request after a
  restart no longer stalls.
- The frontend precomputes a lowercased search string per company/insider once per
  load and debounces the box, so typing costs constant work per item.
- In-memory beats an embedded DB at this scale. SQLite/FTS5 is the escalation path
  only if the data outgrows memory or needs concurrent writers.

**Wide windows are bounded.** Rendering is a single `innerHTML` rebuild, so cost
is total node count. Two caps:

- each company's table shows `ROWS_PER_COMPANY` (25) with a *show all* expander —
  a 2-year window meant 21,416 rows, and nobody reads 400 rows of one company;
- the timeline collapses marks landing on the same pixel and side, keeping the
  largest. They painted over each other anyway, so the strip is unchanged, but a
  busy company costs a node per visible position rather than per transaction.

| Window | Nodes | Render |
|---|---:|---:|
| 2 years, before | 195,746 | 699 ms |
| 2 years, after | 27,529 | 105 ms |
| 2 weeks (default) | 1,881 | 11 ms |

Filter click 74 ms, search 11 ms. True virtualization is the next step if ever
needed — it wasn't, for a 3–7× win from two caps.

---

## The normalized record

Every source maps to one schema (`models.py`):

| field | meaning |
|---|---|
| `issuer_name`, `exchange`, `ticker` | the company the trade is in |
| `insider_name`, `insider_role` | who traded (Director / Officer / Insider …) |
| `entity_type` | `individual` or `institution` (companies, funds, the issuer) |
| `is_issuer_buyback` | the company trading its own shares |
| `transaction_date`, `transaction_type` | ISO date, Buy/Sell/… |
| `shares`, `avg_price`, `total_value`, `currency` | the numbers (CAD/USD) |
| `source`, `source_url`, `scraped_at` | provenance |

A new source = a new module yielding these. Nothing downstream changes.

---

## Watchlist

`companies.json` is keyed by **full legal company name** — the stable identifier.
Tickers are a secondary field because they collide across exchanges: `NFG` is New
Found Gold in Canada but National Fuel Gas in the US; `AE` is a gold explorer
while `AEO` is the apparel retailer.

```json
{ "name": "New Found Gold Corp.", "exchange": "TSXV", "ticker": "NFG", "country": "CA", "confirmed": true }
```

Exchange codes: `TSE`, `TSXV`, `CSE`, `NYSE`, `NASDAQ`.

**Add by name.** `issuers.py` resolves a typed name to candidates and the app shows
a picker — when a name is ambiguous you choose, it never silently guesses.

- Backend: TradingView's public symbol-search (covers TSX / TSX-V / CSE / US),
  isolated behind `search_issuers()` so SEDI's issuer search can replace it later.
- `GET /api/search?q=` → candidates; `POST /api/watchlist` → add one.

---

## The application window

A self-contained local web app — the server is FastAPI on uvicorn, loopback only, no X11 needed —
rendering a scrollable feed of boxes, one per insider, grouped by company. Each
shows buy/sell/total counts, shares and dollars, a buy↔sell ratio bar, and who
traded (name, role, individual/institution/buyback badge).

```bash
insight              # serve on a free port of 127.0.0.1 + open a browser
insight --window     # chromeless desktop window
insight --port 9000  # a fixed address; see "Who gets in" before relying on one
insight --no-browser # headless box: open the URL yourself
```

`--window` uses Chrome's `--app=` mode, and the window's lifetime owns the server —
close it and the server stops. It runs in a dedicated profile so it never disturbs
your main browser, and finds Chrome, Edge, Chromium or Brave automatically (falling
back to Playwright's Chromium) on all three platforms.

**One instance per user** (`instance.py`). The first copy holds an OS file lock
(`instance.lock`) for its whole run and writes its address to `server.json`, both in
the per-OS folder. A later launch finds the lock taken, checks `GET /api/ping`, opens
that address and exits 0; `--port` is ignored then. A copy that is
still starting or closing is waited for, up to 10 s. The lock is taken before anything
touches the records. The OS drops it on a crash, so there is nothing to clean up by
hand. `insight-scrape` is a separate process and does not take it. A launch that meets
an older version still running opens it with `?updated=1`, and the page says to restart.

All app windows share one Chrome, so the server outlives the process it started: it
stops when the profile is no longer in use. A browser tab on a `--window` server still
goes blank when the last app window closes; a background mode is planned.

**Linux desktop entry:**

```bash
./install-desktop.sh              # add InSight to the application menu
./install-desktop.sh --uninstall
```

**macOS / Windows** — run `insight --window`, or pin it: a one-line `.command` file
or Automator app on macOS; a Start-Menu shortcut on Windows (the `insight.exe` shim
lives in the uv tools bin, `uv tool dir`).

Watchlist companies with no data appear as empty cards, so coverage gaps stay
visible.

### Who gets in

`auth.py` decides, `web/security.py` applies it to every request. A route needs a
session unless `_OPEN` names it, so a new one is closed by default; a test walks them
all. A change must also carry `Origin` (a browser always sends it) or `X-InSight: 1`.

0. On Linux, a connection from another user of the computer is refused first
   (`web/peer.py` reads its owner from the kernel).
1. The launcher reads `control` from `server.json` (0600) and posts it to `/api/ticket`.
2. It opens `/?ticket=…`, good once, for 30 seconds. `control` itself is never in a URL
   or a command line. On a Mac, where everyone can read command lines, the browser is
   started with a private file that goes to the address (`window.doorway`).
3. The server swaps the ticket for a session in two halves: an `HttpOnly`,
   `SameSite=Strict` cookie, and a key the page keeps in `localStorage` and sends as
   `X-InSight-Key`. A browser sends a cookie to every port of 127.0.0.1, so another
   program's server can collect it; it cannot read the key. Each start takes a new
   port for the same reason: a service worker another program once left in the browser
   for a fixed address would see both. Data needs both. With a
   passphrase set, the sign-in page gives them out instead, unless "ask" is off.

Wrong passphrases make the next try wait, up to a minute. A browser that was opened
from the icon waits only for its own, so nobody else can hold the owner up.

Sessions are kept in memory: they end after 12 idle hours or 7 days, with **Lock now**,
when the passphrase changes, and when the server stops. A request a page makes on a
timer must pass `{poll: true}` to `fetch`, or an open page never goes idle. `auth.json` holds a scrypt hash only.
The server listens on 127.0.0.1 and has no option for anything else.

To call the API from a script: run `insight --no-browser`, open the printed link with
something that keeps cookies, take `data-key` from the reply, then send it as
`X-InSight-Key` with every request and `X-InSight: 1` with each change.

### API

| Route | Purpose |
|---|---|
| `GET /api/ping` | Which InSight this is: app, version, process id |
| `GET,POST /api/login` | Whether there is a passphrase; sign in with it |
| `POST /api/ticket` | A one-time way in, for the launcher (`X-InSight-Control`) |
| `GET /api/session` | 200 while the session lasts; for a page to ask on a timer |
| `POST /api/lock` | End every session |
| `GET /api/security`, `POST …/passphrase`, `POST …/ask` | The Security page in Settings |
| `GET /api/portfolio?accounts=&q=&sort=&dir=` | Cards, holdings, people, how fresh it is |
| `GET /api/portfolio/slices?mode=&accounts=` | One donut: labels and fractions |
| `POST /api/portfolio/refresh`, `GET …/refresh/status` | Fetch the balances (409 while running); progress, error, and the login waiting for a code |
| `POST /api/portfolio/otp` | That code, or an empty one to cancel |
| `GET,POST /api/portfolio/settings` | Display currency, each person's income range |
| `GET,POST,DELETE /api/portfolio/people` | Broker logins; secrets are never sent back |
| `POST /api/portfolio/private` | Hide amounts; showing them again takes the passphrase |
| `POST /api/portfolio/import` | Bring in a MoneyTor folder; without `go` it only says what is there |
| `POST /api/portfolio/report` | PDF or Markdown download |
| `GET /api/data?months=N` | Companies view, filtered to the window |
| `GET /api/insiders` | Insiders view (`/api/people` is the pre-rename alias) |
| `GET /api/search?q=` | Issuer-name candidates |
| `GET /api/sedi-page?exchange=&ticker=` | A saved SEDI report page |
| `POST,GET /api/insider-search` | Start a SEDI person search / read its result |
| `GET,POST /api/notes` | Per-company notes |
| `GET,POST /api/settings` | Theme preferences |
| `GET,POST /api/autostart` | Open-at-login toggle |
| `GET /api/notify/config` | Alarms + channel settings (a projection, see below) |
| `POST /api/notify/settings`, `/api/notify/test` | Channel setup, test send |
| `POST,DELETE /api/watchlist`, `/api/alarms` | Add / remove |
| `POST /api/refresh`, `GET /api/refresh/status` | Trigger a scrape; poll it for progress |
| `GET /api/insider-finds` | Followed insiders' companies off the watchlist |
| `GET,POST /api/nicknames` | Insider nicknames: read, set or clear |
| `POST /api/notes/summarize` | Suggest a shorter version of a long note |
| `GET,POST /api/stakes` | 13F filers and their quarter-end holdings |
| `GET,POST /api/storage` | Where the records live; move them |
| `GET,POST /api/ai` | Which LLM keys are on; token use |
| `GET,POST,DELETE /api/interviews` | Queue a YouTube link, read or remove results |
| `POST /api/interviews/preview`, `/apply`, `/add` | Review bullets, file them, add the company |
| `GET /api/notifications` | What the last fetches sent |

### Scrape progress

A SEDI fetch is minutes of a browser window doing nothing this page can see, so
the progress bar is the only evidence the app has not hung.

- `scrape_many(..., on_progress=cb)` calls `cb(done, total, label)` before each
  fetch and once at the end. `jobs.progress` publishes it into the job state, and
  `/api/refresh/status` grows `done`, `total` and `label`; the UI polls every 1.5 s.
- **`total` counts only companies actually fetched, not cache hits.** A repeat
  run serves most companies from cache in milliseconds; counting those would park
  the bar at 93% before the slow part began.
- **`total == 0` means "running, count unknown"** — opening the browser, or a
  cache-only run. The UI shows an animated indeterminate bar, because a
  determinate one frozen at 0% is what users read as a crash.
- The callback is wrapped in `contextlib.suppress` — progress is decoration, and
  a bug in the reporter must not cost the scrape it reports on.
- `label` names the company being fetched *now*, falling back to `EXCH:TICKER`
  for the nameless `--tickers` targets.

---

## Alarms & notifications (`notify.py`)

Set an alarm on a **company** ("any insider trade in ATH") or a **person**
("whenever Eric Sprott trades, anywhere") via the 🔔 button.

The two halves live apart on purpose: the **Alarms tab** lists what you watch
(split Companies / Insiders), while delivery setup sits behind **Settings ⚙ ▸
Notifications** — configured once, so it shouldn't sit in front of the list you
actually check. Both read the same `notify.json`; the tab warns when alarms exist
but no channel is enabled.

After every scrape, `evaluate_and_notify` fires any alarm whose target has a
transaction newer than when the alarm was set:

- **Email** — SMTP (e.g. a Gmail app password), HTML with the logo CID-embedded.
- **ntfy** — a free push topic, no credentials.
- No SMS: carrier email gateways are deprecated and unreliable.

**The company name is a link** — to a Google search for `<name> stock price`,
which is the quote, chart and news in one tap. In email it's an anchor on the
name itself; ntfy has no markup, so it travels as headers instead: `Click` opens
the first company, and a person alarm spanning several companies gets one `view`
button each, up to ntfy's limit of three. A *search* rather than a direct
`google.com/finance/quote/TICKER:EXCHANGE` URL, because that wants the exchange
code Google uses (`TSE`, `CVE`, `CNSX`, …) and not the one in our records — a
wrong guess is a dead page, while a search merely shows results.

State lives in `notify.json` **in the app folder, never the repo**. The
SMTP password is in the vault (`vault.py`) and masked in API responses. Sends are best-effort and wrapped, so a
notification failure never breaks a scrape, and an alarm's `seen` baseline only
advances once a channel actually delivered — a transient outage retries.

### Three bounded things

- **Alarms only look back `ALERT_HORIZON_DAYS` (90).** `seen` used to re-baseline
  to an alarm's *entire* history on every fire, so it grew forever — 103 alarms
  reached 28,604 keys and 3.1 MB, re-read and re-written every scrape. Bounding
  the scan makes older keys safe to forget (→ 1,731 keys, 0.2 MB); stale ones drop
  on the next scrape, so upgrades self-migrate. Trade-off accepted: a backfilled
  old filing won't alert, and an alert about last year's trade is noise, not news.
- **`/api/notify/config` publishes a projection.** Returning alarms verbatim
  shipped those `seen` keys to a browser that never reads them — 2.8 MB against
  56 KB of actual data, the app's largest payload. `public_config` whitelists what
  the UI renders (id, type, label, name, exchange, ticker, created) → ~16 KB. A
  whitelist, not a `seen`-shaped blocklist, so a new bookkeeping field can't
  silently start being published.
- **Every notification is traceable.** Title is always `InSight: <target>` —
  naming *what* fired, never a bare count. Each carries a monotonic index in the
  body (`#N`) and is appended to `notifications.log` (JSONL, append-only): index,
  timestamp, target, message lines, per-channel outcome. The next index derives
  from the log itself, and logging is best-effort.

---

## Portfolio (`portfolio/`)

Balances from Questrade and Wealthsimple, for a family. The maths is in `moneytor/`; this
part keeps the logins, runs the refresh and decides what the page may see. The tab and its
two settings pages are in `webui/js/portfolio.js`.

- **Where it lives.** The vault has the logins, the rotating tokens and the choices.
  `portfolio/snapshot.enc` has the last balances, encrypted with the same key. Both are in
  the per-OS folder and do not move with the records. `sectors.json` and `listings.json`
  there are optional corrections, plain text, with tickers only.
- **One refresh at a time**, in a slot of its own, and no login can change during it. New
  data replaces the old in one step. A login that fails keeps its last accounts (`behind` in
  the snapshot says from when) and the error says whose it was. If all fail, nothing changes.
- **Wealthsimple's code.** The refresh stops and `refresh/status` has `needs_otp`, with an
  id. Any signed-in window may answer; the first one wins. It gives up after 5 minutes.
- **Private mode is kept by the server:** amounts, share counts and income ranges are not
  in any reply. Neither is the price of a GIC or bond, which is what it is worth.
  It is for working where others can see the screen, not against someone who studies the
  replies: percentages stay, and public prices with them allow estimates.
- **Charts.** A symbol opens the Chart tab through `openChart`. TradingView cannot tell the
  page that it lacks a listing, so the holding's stockanalysis.com address is beside it.
- **Colours.** `--pie-1` to `--pie-8` in every theme, in an order that keeps neighbours apart
  for colour-blind readers. Account groups keep theirs everywhere. Past eight parts: grey.
- **Closing waits for a sign-in** under way, up to about two minutes, and ignores further
  signals: the old Questrade token is spent, and the new one must be saved.
- **Coming from MoneyTor:** close it, then use Settings ▸ Portfolio, or run
  `insight --import-moneytor FOLDER` with InSight closed too. It
  shows counts, asks, copies what is not here yet with the tokens last, and reads it back.
  The old folder is not changed. From then on refresh in InSight only: a Questrade token
  works once.
- **Going back to MoneyTor.** Its folder was never changed, so open it as before. Its
  Questrade token is spent: make a new one in Questrade's App Hub and put it in its `.env`.
  Wealthsimple may ask for a code. Do not refresh in InSight any more.

---

## Open at login (`autostart.py`)

Writes the file the platform already looks for, rather than inventing a mechanism:

```
Linux    ~/.config/autostart/insight.desktop      XDG Desktop Entry
macOS    ~/Library/LaunchAgents/<label>.plist     launchd, RunAtLoad
Windows  %APPDATA%\…\Startup\InSight.cmd          Startup folder
```

All three are per-user files in the user's own home: no admin rights, no
system-wide daemon, and deleting the file is a complete uninstall — deliberate,
because something that starts itself at login should be switchable off even by
someone who no longer has the app to switch it off with. The Startup page shows the
exact path for that reason.

- **Absolute path, resolved at enable time.** A login session often has a different
  PATH than the terminal, and a bare command name is the classic way an autostart
  entry silently does nothing. Falls back to `python -m insight.app` in a source
  checkout.
- **The command is a list of arguments, never a joined string.** A home directory
  with a space is ordinary on macOS and Windows, and all three formats treat a bare
  space as an argument separator — joining then splitting turned
  `/Users/Jo Smith/.local/bin/insight` into two broken arguments and the entry
  silently never launched. Each format quotes its own way: the Desktop Entry
  `Exec=` key per spec, `start ""` with the path quoted on Windows, and the plist
  built with `plistlib` so `&`, `<` and `>` are escaped properly.
- **`RunAtLoad` but deliberately not `KeepAlive`** — this is an app the user may
  close, not a daemon to resurrect.
- **Windows uses `start ""`** so no console window lingers, and is written with
  `newline=""`: the content already carries CRLF, and Python's translation would
  otherwise produce `\r\r\n`.

Tests fake `sys.platform` and `Path.home()`, so all three platforms are covered
wherever they run, and the plist is parsed with `plistlib` rather than
string-matched.

---

## Themes

Every colour comes from a CSS variable, so a theme is just a re-declaration of the
same set under `[data-theme="id"]`. Ten ship, shelved by `mode`:

- **Dark** — Dark (the `:root` default), Midnight, Terminal, Caramel, Chic
- **Light** — Light, Newsprint, Sage, Lemon, Canadian

Terminal is the only one that also swaps `--font`, to a monospace stack.

Adding one means **three edits that must agree**, all test-enforced:

1. a `[data-theme="id"]` block declaring **every** variable — a missing one
   silently inherits the Dark value, which is how a light theme grows one
   unreadable dark patch;
2. an entry in the `THEMES` array in `webui/js/settings.js` (id, name, description);
3. the id in `THEMES` in `settings.py`, which validates what gets saved.

`tests/webui/theme.test.mjs` enforces: stylesheet and picker agree; every theme
declares the full variable set; no colour is hardcoded outside a theme block;
every value parses as a colour; a declared `mode` matches its actual background
luminance; the accent never doubles as buy or sell.

Plus **WCAG contrast** — body text ≥ 7:1 (AAA); secondary text, accents, button
ink and buy/sell ≥ 4.5:1 (AA). Not decoration: Sage originally shipped a mid-green
`--buy` at 3.16:1 on green paper, and buy/sell carry the meaning of the whole app.

### Following the system

`settings.json` holds four fields, not one:

```json
{"theme": "dark", "auto": false, "auto_dark": "dark", "auto_light": "light"}
```

- `auto` off → paint `theme`. On → ask the OS via `prefers-color-scheme` and paint
  `auto_dark` or `auto_light`. That's why the two shelves earn their keep: while
  following, a click sets that shelf's pick, so Chic at night and Sage by day.
- `theme` is untouched throughout, so turning the toggle off restores the
  hand-picked theme.
- The backend validates each field against its own shelf — a light theme stored as
  `auto_dark` would make the app get *brighter* when the OS goes dark.
- Stored server-side, so it survives a cleared cache and follows the user between
  a browser tab and the `--window` app (different profiles).
- Also mirrored to localStorage and applied by `<script id="theme-boot">` in
  `<head>`: the server copy can't be read before first paint, so without that
  cache every load flashes the default. It caches the *preference*, not the
  resolved theme — the OS may have changed since, so the boot script re-resolves.

Two subtleties in the live-update path, both of which bit during development:

- the `MediaQueryList` is held in a module-level binding — an unreferenced one can
  be collected and take its listener with it;
- the theme is re-resolved on `visibilitychange`, because not every environment
  delivers `change` (Chromium under devtools colour-scheme emulation doesn't).

---

## Layout

```
pyproject.toml        packaging + the `insight` / `insight-scrape` commands
install-desktop.sh    Linux app-menu launcher installer
insight/
  app.py              the `insight` command: arguments, one instance, window or browser
  web/                the HTTP API: one route file per topic, security.py, server.py
  refresh.py          what Fetch all and Find companies do, in a background thread
  jobs.py             the one browser-fetch slot and its progress
  interview_jobs.py   the interview queue; filing bullets into notes
  window.py           finding Chrome, the app window, its profile
  files.py            the one way to write a file, and the cross-process lock
  errors.py           what the page is told when something breaks; insight.log
  scrape.py           insight-scrape CLI (targets, output, prune commands)
  batch.py            one scraper over many companies: cache, block streaks, progress
  sedi.py             SEDI scraper (headful, persistent profile, bot-walled)
  store.py            dated snapshots -> one deduplicated, incrementally folded store
  aggregate.py        records -> company / insider views (+ in-memory access cache)
  models.py           InsiderTransaction schema + parsing helpers
  edgar.py            SEC EDGAR client + Form 4 parser (US companies; no browser)
  finds.py            followed insiders' trades off the watchlist ("not on your list")
  stakes.py           SEC 13F quarter-end holdings for filers added by name
  storage.py          choose where the records live, and move them there safely
  notify.py           alarms + notifications (email / ntfy)
  notes.py            per-company user notes + insider nicknames
  note_summary.py     a long note -> a shorter suggestion, each bullet checked
  interviews.py       YouTube transcript -> per-company bullets
  llm.py              routes one LLM call across the free-tier keys turned on
  ai.py               which LLM keys are on; keys typed in Settings go in the vault
  vault.py            passwords and keys, encrypted; the key is in the OS keychain
  portfolio/          the family's portfolio: logins, refresh, what the page gets, import
  auth.py             sessions, launcher tickets, the passphrase
  claude_code.py      the user's `claude` CLI as an interview engine
  settings.py         theme preferences; kept apart from notify.json
  profiles.py         Chromium cache caps + pruning (keeps cookies / CAPTCHA)
  autostart.py        per-user 'open at login' entry, per OS convention
  instance.py         one running app per user: file lock + address for later launches
  issuers.py          name -> issuer-candidate resolver (+ watchlist add / remove)
  paths.py            per-user data / config / profile dirs (cross-platform)
  companies.default.json  seed watchlist, copied to the app folder on first run
  webui/              the single-page UI: index.html, css/, js/ (one file per tab)
moneytor/         the portfolio engine; imports nothing of `insight` (a test checks)
  domain/ aggregation/ fx/ tax/   accounts, holdings, Decimal money, USD<->CAD, tax fit
  connectors/     Questrade and Wealthsimple, behind one protocol; the app supplies
                  where tokens are kept (`TokenStore`)
  service.py      log in and fetch everyone's accounts; the demo portfolio
  persistence/    last portfolio (encrypted by the functions the app passes in), choices
  presentation/   rows, donut slices, sorting, search and tax text for the page
  reporting/      the portfolio as Markdown or PDF
  config/         reads an old MoneyTor `.env`, for importing it once
```

The editable watchlist and all output live in the per-user app folder, not the repo.

---

## Tests

```bash
uv sync --group dev            # pytest, ruff, mypy, …
uv run pytest                  # everything, incl. the Node UI suite via a bridge
node --test tests/webui/*.test.mjs   # the browser-UI suite alone
uv run ruff check insight moneytor tests
uv run mypy insight moneytor   # strict on the pure core; glue modules relaxed
```

Three layers, each covering what the one below it can't:

### 1. `tests/*.py` — pure logic (pytest)

Parsing, classification, aggregation math, average cost, history merge/dedup,
delisted filtering, watchlist add/remove, store folding, notes, settings, profile
pruning, autostart, path handling. No network, no browser.

Network/browser code is isolated behind pure helpers (`_extract_tickers`,
`_no_insider_page_kind`, `_row_to_record`, …) so it's tested with sample inputs
rather than live HTTP. Don't unit-test the live fetch.

`tests/test_app_http.py` covers the HTTP layer for real: it binds a
`web.server.Server` on an ephemeral port and talks to it over loopback —
routing, status codes, and the JSON shapes the UI depends on. Every path the
handler touches (`DATA_DIR`, `CONFIG`, the `paths.*_file()` helpers) is
monkeypatched into `tmp_path`, so a test can never touch the developer's own app
folder, and `refresh.do_refresh` is stubbed because the real job launches a browser.

### 2. `tests/webui/` — UI logic (Node's built-in runner)

All the app's interaction logic lives in `webui/js/`, so it gets its own suite —
on `node --test`, so there is still **no npm install, no `package.json`, no build
step**.

`harness.mjs` reads the scripts in the order the real `index.html` lists them and
evaluates them in a `node:vm` against a small DOM stub, so the tests exercise shipped code
rather than a copy. Two gotchas when writing them:

- Top-level `function` declarations land on the vm context (`ctx`); `let`/`const`
  bindings (`STATE`, `BULLET`, `NAV_MAX`, arrow-function helpers) are lexically
  scoped and reached through `lex`, which the harness exposes via live getters.
- Arrays returned from the vm carry that realm's prototype — wrap in `Array.from()`
  before `assert.deepEqual`.

Covers bullet normalization and note escaping, timeline geometry (nothing clipped,
radii ordered by share count), the back-stack state machine (typing collapses to
one step, the cap drops the oldest), cross-link markup, the theme palette contract,
alarm grouping, and markup invariants — including that the preselected `<option>`
and `STATE.range` still agree, the same fact stated in two places.

### 3. `tests/test_e2e_browser.py` — real browser (Playwright)

The vm harness has no renderer, no focus model and no keyboard, so a keydown
handler can look perfect and never fire, and a layout can overflow a phone screen
with every unit test green. That gap is covered by driving the real page in
Chromium — already a scraper dependency, so nothing new is installed. Tests *skip*
rather than fail when the browser binary is missing; CI installs it explicitly.

Scope is deliberately narrow — only what needs a browser:

- **real keys** — Enter opening the next bullet, Backspace removing an empty one,
  Ctrl+Enter saving, Escape discarding;
- **real focus** — Tab / Shift+Tab cycling inside the settings dialog, focus
  returning to the ⚙ on close, Alt+← inert while the dialog is up;
- **computed styles** — a theme actually repainting the body, Terminal actually
  switching to monospace;
- **geometry** — no horizontal overflow at 375 px, the dialog fitting a phone
  screen, the timeline staying one thin row, the table scrolling inside its card.

Every page is watched for uncaught JS errors, failing the test on teardown.
Anything provable without a browser belongs in `tests/webui/` — these are ~6 s
against ~1 s for everything else.

### Concurrency

The server is a `ThreadingHTTPServer`, so any read-modify-write of a JSON file
needs a lock **plus a unique temp name** + `os.replace` (see `notes.py`,
`store.py`). A fixed temp name lets two writers interleave.
`tests/test_concurrency.py` proves it by racing overlapping writers — before the
fix, 30 concurrent note saves left 2 notes.

---

## CI

`.github/workflows/` runs on every push and PR:

- ruff (check + format), mypy, pytest;
- the Node UI suite, through pytest's bridge (`tests/test_webui_js.py`). Node is
  installed explicitly, and on CI (`CI` set) the bridge fails rather than skips
  when node is missing, so the UI tests cannot quietly stop running;
- `uv sync --locked`, so a `pyproject.toml` change without its `uv.lock` fails;
- Chromium for the e2e tests, cached on the resolved Playwright version so the
  ~150 MB download happens once;
- `gitleaks` over the full history, a server-side backstop to the pre-commit hook.
