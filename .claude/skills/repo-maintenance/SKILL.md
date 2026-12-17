---
name: repo-maintenance
description: Runs a maintenance pass on the InSight repo. Audits first, read-only (gates, privacy, dead code, house rules, test isolation, stale docs, dependencies, hygiene), then applies small verified fixes that never change what the app does. Use when asked to clean up, tidy, solidify or maintain the repo, hunt dead code or stale docs, or check the repo before a release.
---

# InSight repo maintenance

Leave the repo **green, no bigger, and truthful**. Maintenance never changes
what the app does: a fix that changes behaviour is a feature or a bug fix, and
goes to the owner as a finding instead.

Copy this checklist into your reply and tick it as you go:

```
- [ ] 0. Ground rules read
- [ ] 1. Baseline recorded (gates, isolated tests, CI)
- [ ] 2. Audit done, read-only (lanes A-H)
- [ ] 3. Findings ranked and shown to the owner
- [ ] 4. Fixes applied, one theme per commit, gates green after each
- [ ] 5. Final gates, outgoing scan, handover, report
```

## 0. Ground rules

- Read `CLAUDE.md` (the rulebook this pass enforces), `CLAUDE.local.md`, and
  the top of `HANDOVER.local.md`: section 3 and the open items. Don't re-ask
  what the handover records as decided.
- **Audit before you touch anything.** Steps 1-3 change no tracked file. If a
  command rewrites one anyway, `git diff --stat`, restore exactly those files
  with `git restore <file>`, and record it as a finding. Never `reset --hard`
  or `checkout .`: the owner may have uncommitted work.
- **Never commit `*.local.md`.** Stage explicit paths (`git add <file>...`),
  never `git add -A` or `-f`, and read `git diff --cached --name-only` before
  every commit.
- **Never read or write the user's data.** That is the records folder (where
  `paths.app_dir()` points, often a synced folder), the per-OS folder
  (`ai.json`, `notify-secrets.json`), browser profiles (their cookies are a
  solved CAPTCHA), `.env`, and `~/.local/share/InSight-backups`. Print names
  and counts, never contents.
- **No live traffic.** Don't run SEDI, EDGAR, TradingView, YouTube or an LLM,
  and don't start `insight` or `install-desktop.sh`; read them instead.
  `gh run list` and `uv run --with` downloads are fine.
- **Never without the owner's yes:** delete a tracked file; rename a stored
  JSON file or key, an API route, a CLI flag or a setting (data on disk and the
  daily timer depend on them); rewrite history; push; bump a dependency; change
  CI, pre-commit or the systemd unit; change how a damaged file is handled.
- **Scanner output is evidence, not permission.** Confirm every hit by reading
  the code and grepping every use, including the string places in lane B.
- **Prefer deleting to adding.** No new modules, helpers or dependencies; run
  one-off tools with `uv run --with <tool>`.

## 1. Baseline

```bash
git status --short --branch && git log -5 --oneline
gh run list -L 3                                   # is main already red in CI?
uv sync --group dev --locked
uv run ruff check insight tests
uv run ruff format --check insight tests
uv run mypy insight
node --test tests/webui/*.test.mjs 2>&1 | grep -E '^ℹ (tests|pass|fail)'
```

Then the test suite, with no network but localhost (the e2e tests serve on
127.0.0.1), watching that the user's real folders do not change. Only names
and counts are printed; nothing in them is read:

```bash
m=$(mktemp); dirs=$(uv run --no-sync python -c 'from insight import paths; print(paths.app_dir(), paths.local_dir())')
timeout 600 uv run --no-sync --with pytest-socket python -m pytest -q -p no:cacheprovider \
  --disable-socket --allow-hosts=127.0.0.1,localhost,::1 \
  --durations=10 --cov=insight --cov-report=term:skip-covered
for d in $dirs; do echo "changed in a user folder: $(find "$d" -newer $m -type f 2>/dev/null | wc -l)"; done
rm -f $m; ls -d /tmp/insight-tests-* 2>/dev/null   # the guard's folder; must be gone
```

`tests/conftest.py` points the data and config folders (`XDG_*`,
`LOCALAPPDATA`, `APPDATA`) at a throwaway folder before any test imports
insight, and deletes it when the run ends. So any count above zero is a leak:
a test got around that guard. Close the app first (`insight` and the daily
timer write there too), or a count can be theirs. Known ways around the
guard: `monkeypatch.undo()` (it undoes fixtures as well as the test's own
patches), a test that sets `XDG_*` or `HOME` itself, and macOS, where the
folders follow `Path.home()`. Hunt with
`grep -nE 'monkeypatch\.undo|XDG_|LOCALAPPDATA|setenv\("HOME' tests/*.py`.
A test that fails here but passes when run alone depends on the order or on
this machine. Both are T1. Leave `XDG_CACHE_HOME` alone: Playwright finds its
browsers there, and redirecting it silently skips the e2e tests.

Record HEAD, each gate, pytest and Node test counts (pytest runs the Node
suite as one test), the skipped count (above zero usually means Playwright's
browsers were not found), coverage, the ten slowest tests and any warnings. A red gate is
T1: finish the read-only audit, then fix it first.

## 2. Audit (read-only)

Write each finding as `[lane] file:line - what - evidence - fix - tier`.

### A. Privacy and secrets
- Nothing private is tracked, and the local files are excluded (the first must
  print nothing, the second must name `.git/info/exclude`):
  ```bash
  git ls-files | grep -iE '(^|/)\.env$|\.local\.md$|secrets|token_usage|llm_usage|interview-report|\.unreadable-'
  git check-ignore -v HANDOVER.local.md CLAUDE.local.md
  ```
- Secret `.env` values in tracked files and history, as counts only. Only
  secret-shaped keys; `${VAR}` references, URLs and model ids are not secrets:
  ```bash
  h=$(mktemp); git log --all -p > "$h"
  grep -E '^[A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|CONTACT)=' .env | grep -v '=["]*\${' | \
    while IFS= read -r l; do v=${l#*=}; v=${v//\"/}; [ ${#v} -ge 6 ] || continue
      echo "${l%%=*}: files=$(git ls-files -z | xargs -0 grep -lF -- "$v" | wc -l) history=$(grep -cF -- "$v" "$h")"; done
  rm -f "$h"
  ```
- Home paths and the login name: `git grep -nF "$HOME"` must print nothing;
  `git grep -nwF "$(whoami)" -- ':!LICENSE'` hits only the SPDX/copyright lines.
- `.env.example` holds placeholders only, and each key it lists is read by the
  code (`grep -rn "environ\|getenv" insight`). Keys starting `INSIGHT_LLM_` are
  read by prefix in `llm.routes_from_env`; don't flag them.
- History: `$(ls ~/.cache/pre-commit/*/golangenv-*/bin/gitleaks | head -1) git --no-banner`.
  If that binary is absent, skip: CI's secret-scan workflow runs gitleaks.
- Branches: `git branch -a` (fetching would be network; leave it to the owner).

### B. Dead code
- Python: `uv run --with vulture vulture insight --min-confidence 60`. Expected
  false positives: `do_GET/do_POST/do_DELETE/log_message` (http.server calls
  them), dataclass and TypedDict fields (stored or asserted by tests),
  constants used only by tests. Commented-out code: `uv run ruff check --select ERA insight`.
  (`print` is the CLI's output in scrape, sedi, batch and interviews: not debt.)
- UI functions and top-level consts used only at their definition:
  ```bash
  f=insight/webui/index.html
  { grep -oE '^\s*(async )?function [A-Za-z_$][A-Za-z0-9_$]*' $f | awk '{print $NF}'
    grep -oE '^const [A-Za-z_$][A-Za-z0-9_$]*' $f | awk '{print $2}'; } | sort -u | \
    while read n; do [ "$(grep -ow -- "$n" $f | wc -l)" -le 1 ] && echo "$n"; done; true
  ```
- CSS classes defined in `<style>` and named nowhere else, and API routes
  (`path == "/api/..."`, also `path in (...)`) that no `fetch("/api/...")` in
  `index.html` calls. `/api/people` is a documented alias: keep it.
- **References hide in strings.** Before calling anything dead, grep its name
  as a string: template literals (`` `tl-${m.cls}` `` builds `tl-buy`), `data-*`
  attributes and delegated `closest(".x")` handlers, route strings,
  `[project.scripts]`, argparse `dest`s, the `LEXICAL` list in
  `tests/webui/harness.mjs` (tests reach `const`s only through it), and
  `monkeypatch.setattr(module, "name", ...)`.
- Every `shortcut:` comment: is its limit still true?

### C. House rules (CLAUDE.md)
- Files the app reads, changes and saves back must be read through
  `paths.read_json` (store.py has its own), or a damaged file is read as empty
  and the next save erases it. Candidates:
  `grep -nE 'json\.loads?\((.*read_text|open)' insight/*.py`. Ignore network
  replies and caches that are re-fetched; flag records: companies.json,
  sedi_history.json, notes, nicknames, notify, settings, stakes, interviews,
  insider_finds, the LLM ledger.
- Every read-modify-write holds a lock and writes a unique temp file plus
  `os.replace`: `grep -nE 'write_text\(|\.open\("w"' insight/*.py` (the
  `os.fdopen(fd, "w")` lines are that pattern already). Snapshots, caches and
  debug pages written once by one process are fine.
- No colour literal outside a `[data-theme]` block (the theme tests check
  variables, not literals): `grep -nE '#[0-9a-fA-F]{3,8}\b|rgba?\(' insight/webui/index.html | grep -v -- '--[a-z0-9-]*:'`.
- `do_GET/do_POST/do_DELETE` each start with `if self._refused():`.
- `paths.RECORD_NAMES` names every file the app keeps beside the records and
  never a secret (`ai.json`, `notify-secrets.json`).
- mypy: `strict = true` globally; only `sedi`, `app`, `notify` are relaxed in
  `pyproject.toml`, and CLAUDE.md must say the same.
- `sedi.py` pins no user agent (`grep -nE 'Chrome/[0-9]+|user_agent='`); SEDI
  is not in `~/.config/systemd/user/insight-scrape.service` (read it, don't change it).
- SPDX header in every tracked `.py`, `.sh`, `.mjs`:
  `for x in $(git ls-files '*.py' '*.sh' '*.mjs'); do grep -q SPDX $x || echo $x; done`.

### D. Tests
- Step 1's watched test run is this lane's main check: a leak or an
  isolation-only failure is T1, never "flaky". Note every leaked file, not
  just the loudest: one leak can hide another.
- Import-time side effects: a module-level call that creates a file (for
  example `CONFIG = paths.config_file()` in `app.py` seeds a watchlist) runs
  before any fixture. Find them with
  `grep -nE '^[A-Z_]+ = paths\.' insight/*.py`; the conftest guard is what
  keeps them harmless, so never remove it.
- Alert tests date trades relative to today (`days_ago()` or an equivalent); a
  fixed date silently disables them once it passes `ALERT_HORIZON_DAYS`.
- Coverage gaps that matter: notify, store, storage, stakes, sedi and edgar
  parsing, llm routing. `scrape.py`'s CLI glue and `app.py` handlers are
  covered through HTTP tests; low numbers there are expected.
- Tests that assert nothing, are skipped, or duplicate another.

### E. Docs tell the truth
- Modules: `for m in insight/*.py; do b=$(basename $m); [ $b = __init__.py ] || grep -q "  $b" CLAUDE.md || echo $b; done`.
- Routes: compare app.py's routes with the route list in CLAUDE.md's Layout.
- Commands and flags in CLAUDE.md, README.md and DEVELOPER_README.md exist
  (`uv run insight-scrape --help`, `uv run insight --help`).
- Names of removed things in comments, docstrings, `.env.example` and docs:
  `git grep -nE 'MarketBeat|marketbeat\.py|--discover|<anything CLAUDE.md says was removed>'`.
  Saying it *was* removed is fine; describing it as current is a finding.
- `docs/*.md` plans and research notes: one that is done or overtaken says so
  in a status line at the top (don't rewrite history in the body).

### F. Dependencies
- Unused or undeclared: `uv run --with deptry deptry insight`.
- Outdated: `uv lock --upgrade --dry-run`. Report, don't upgrade. `playwright==`
  is pinned on purpose (browser builds); the ruff `rev:` in
  `.pre-commit-config.yaml` must move with ruff in `uv.lock`.

### G. Repo hygiene
- Junk on disk: `git status --porcelain --ignored`. Report names only; `data/`,
  `icon.png` and reports may be the owner's. Never delete them.
- Branches merged into main: `git branch --merged main`.
- CI runs the same gates as step 1 (`.github/workflows/`): `--locked` on
  `uv sync`, ruff, format, mypy, pytest. A difference needs the owner's yes.

### H. Shape (report only)
- `wc -l insight/*.py insight/webui/index.html | sort -n | tail -5` and
  `uv run ruff check --select PLR0915 --statistics insight`. A split is T4:
  list it, never do it during maintenance.

## 3. Rank and ask

| Tier | What | Default |
| --- | --- | --- |
| T1 | Red gate or CI; secret or private data exposed; a test that leaks into user folders or fails only in isolation | Fix first; ask before any history rewrite |
| T2 | Docs that state something false; a broken house rule | Fix |
| T3 | Dead code, unused deps, stale plans, test gaps | Fix once every use is checked |
| T4 | Style, refactors, splits, upgrades, CI or config changes | List only |

Mark each finding **fix now** or **needs a decision** (anything under "never
without the owner's yes"). If the owner asked for an audit, stop here. If they
asked for a clean-up, show the list and go on with the fix-now items.

## 4. Fix

- One theme per commit ("make the watchlist save atomic", "docs match the code").
- After each fix run the tests nearest it plus `ruff check` and `mypy`; before
  each commit, all of step 1. Red means undo that fix, not patch around it.
  Read each gate's last line: "Found 1 error" is red even when the next
  command passes. Docstring and comment edits count; E501 is the usual one.
- Prove a new test: it must fail without the fix (`git stash push <file>`,
  run it, `git stash pop`) and pass with it, three runs in a row if it
  involves threads.
- A fix to a house rule gets a test that fails without it.
- A deletion is preceded by the grep (lane B's string places included) that
  shows no use. A test may be deleted only as dead or duplicate.
- Stage explicit paths. New `.py` files get their licence header from the
  pre-commit hook, which aborts that commit: re-add and commit again. Never
  `--amend` to retry; HEAD is still the previous, maybe pushed, commit. When
  a hook fails, the files stay staged: fix, `git add` the same paths, and
  commit again with the same message.
- Commit message: what changed and why, plain sentences, then the attribution
  line the session gives you.

**Red flags: stop and rethink if you are**
- writing more lines than you delete (a fix plus its test is the exception),
- creating files other than a test that pins a fix,
- changing a test's expected value to make it pass,
- silencing a linter without a one-line reason beside it,
- changing anything the owner can see in the app.

## 5. Finish

1. All of step 1 again; compare. Coverage must not drop, no user folder may
   change, and test counts drop only by tests removed as dead.
2. Outgoing scan over `git diff origin/main..HEAD` and
   `git log origin/main..HEAD --format=%B`: lane A's secret loop and home-path
   grep, and no `*.local.md` in `git diff --name-only origin/main..HEAD`.
3. Update `HANDOVER.local.md` (never committed): what was done, what waits.
4. Report: baseline vs final numbers, commits made, findings waiting for a
   decision. **Push only when the owner asks**, then watch `gh run list -L 2`.

## Stop when
- every fix-now finding is fixed or undone,
- the gates, the watched test run and CI are green, and
- every remaining finding is written down for the owner.
