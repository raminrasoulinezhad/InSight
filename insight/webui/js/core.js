// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// A currency code comes from a filing and goes into HTML, so only letters pass.
const curCode = c => String(c || "").replace(/[^A-Za-z]/g, "");
const fmtMoney = (v, cur) => {
  cur = curCode(cur);
  if (!v) return (cur||"") + "0";
  const abs = Math.abs(v); let s;
  if (abs >= 1e9) s = (v/1e9).toFixed(2)+"B";
  else if (abs >= 1e6) s = (v/1e6).toFixed(2)+"M";
  else if (abs >= 1e3) s = (v/1e3).toFixed(1)+"K";
  else s = v.toFixed(0);
  return (cur ? cur+" " : "$") + s;
};
const fmtShares = n => !n ? "0" : n.toLocaleString();
const fmtPrice = (v, cur) => v == null ? "—" :
  (curCode(cur) ? curCode(cur)+" " : "$") + v.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:4});

let STATE = { view:"companies", data:null, insiders:null, q:"", qnorm:"", filter:"all", range:"d14",
              notify:null, alarmKeys:new Set(), alarmById:{}, sediPages:new Set(),
              // per-company notes: saved text, which editors are open, and any
              // unsaved draft (kept so a re-render — filter/search — never eats
              // what you were typing)
              notes:{}, notesOpen:new Set(), noteDraft:{}, nicknames:{},
              // back-stack of previous {view,q,filter,range}, plus the kind of
              // the last step (so typing bursts collapse) and any pending jump
              nav:[], navKind:null, jump:null,
              theme:document.documentElement.getAttribute("data-theme") || "dark",
              chartSymbol:"", chartQ:"", chartSymbols:[],
              // mirrors settings.json; `theme` is the manual pick, auto_* are
              // the per-mode picks used when following the system
              themeCfg:{theme:"dark", auto:false, auto_dark:"dark", auto_light:"light"},
              settingsPage:"theme", settingsOpener:null, autostart:null, storage:null, ai:null,
              // the insider whose SEDI lookup is in flight, so the shared
              // refresh poll knows to show results instead of reloading the feed
              pendingInsider:null, insiderFindOpener:null,
              interviews:[], ivQueue:[], ivEngines:{}, ivEngine:{interview_engine:"free", claude_model:"sonnet"},
              suggest:null, interviewError:null,
              expanded:new Set(),   // companies showing their full row list
              // Companies / Insiders: list names that have no alarm, so the
              // ones that will not notify you can be reviewed in one place.
              unalarmed:false };

// Alarm identity — must match notify.alarm_key on the backend.
const personKey = n => "person:" + (n||"").trim().toLowerCase().replace(/\s+/g," ");
const companyKey = (ex,tk) => "company:" + (ex||"").toUpperCase() + ":" + (tk||"").toUpperCase();
function bellBtn(type, d){
  const key = type === "person" ? personKey(d.name) : companyKey(d.exch, d.ticker);
  const on = STATE.alarmKeys.has(key);
  const attrs = type === "person"
    ? `data-atype="person" data-name="${esc(d.name)}"`
    : `data-atype="company" data-exch="${esc(d.exch)}" data-ticker="${esc(d.ticker)}"`;
  return `<button class="bell${on?' on':''}" ${attrs} data-label="${esc(d.label)}"
    title="${on?'Remove alarm — you are notified of new transactions':'Set an alarm for new transactions'}">🔔</button>`;
}

/* ---- the tabs ----------------------------------------------------------- */
// One entry per tab, added by the tab's own file:
//   load()    fetches what it shows (a throw becomes "Failed to load <what>")
//   render()  draws it into #feed
//   controls  the search box's hint, for a tab that uses the shared filter row
const VIEWS = {};

// Every request carries the key landing.js or signing in kept. One made on a timer
// says so with `poll`, or a page left open would keep itself signed in.
// When the session has ended (12 hours unused, or a restart), the sign-in page
// follows. Not while something is being typed, which that would lose.
const plainFetch = globalThis.fetch;
const signInPage = () => location.replace("/?signin=1");
let closed = false;
globalThis.fetch = async (url, {poll, ...opts} = {}) => {
  if (closed) throw new Error("InSight has closed.");
  const headers = {...opts.headers, "X-InSight-Key": localStorage.getItem("insight-key") || ""};
  if (poll) headers["X-InSight-Poll"] = "1";
  const r = await plainFetch(url, {...opts, headers});
  if (r.status === 401){
    if (document.querySelector("textarea"))
      toast("Signed out. Copy what you typed, then reload the page.");
    else signInPage();
  }
  return r;
};

// Lock now in one window empties the others at once, and within half a minute in
// another browser.
const lockNews = new BroadcastChannel("insight-lock");
lockNews.onmessage = signInPage;

// When InSight has gone, this page asks nothing more: whatever program gets the
// address next could answer with a sign-in page of its own.
async function checkOpen(){
  try { await fetch("/api/session", {poll:true}); }
  catch {
    if (closed) return;
    closed = true;
    const said = "InSight has closed. Open it again from its icon.";
    if (document.querySelector("textarea")) toast(said + " Copy what you typed first.");
    else document.body.textContent = said;
  }
}
setInterval(checkOpen, 30000);

async function getJson(url){ return (await fetch(url)).json(); }

function render(){ return VIEWS[STATE.view].render(); }

function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
// A link out of the app. Anything but https (javascript:, data:) goes nowhere.
const extLink = url => /^https:\/\//i.test(url || "") ? esc(url) : "#";

/* ---- cross-navigation + a short back-stack ------------------------------- */
// The two tabs are the same trades sliced differently, so following a name from
// one to the other is the natural move: an insider's company card opens that
// company, a company's transaction row opens that insider. Each jump just sets
// the tab + search box — no new endpoint, and the target is filtered to exactly
// what you clicked.
const NAV_MAX = 10;

const navSnapshot = () =>
  ({view:STATE.view, q:STATE.q, filter:STATE.filter, range:STATE.range});
const sameNav = (a, b) =>
  a.view === b.view && a.q === b.q && a.filter === b.filter && a.range === b.range;
const sameButQuery = (a, b) =>
  a.view === b.view && a.filter === b.filter && a.range === b.range;

// Called *before* a state change, so it records where you're leaving from.
function pushNav(kind){
  const snap = navSnapshot();
  const last = STATE.nav[STATE.nav.length - 1];
  if (last && sameNav(last, snap)){ STATE.navKind = kind; return; }
  // A burst of typing is one step, not one per keystroke — otherwise a search
  // would flush the whole stack before you could go back anywhere useful.
  if (kind === "search" && STATE.navKind === "search" && last && sameButQuery(last, snap)){
    return;
  }
  STATE.nav.push(snap);
  if (STATE.nav.length > NAV_MAX) STATE.nav.shift();   // keep the newest NAV_MAX
  STATE.navKind = kind;
  syncBackBtn();
}

function syncBackBtn(){
  const b = document.getElementById("back");
  b.disabled = STATE.nav.length === 0;
  b.textContent = STATE.nav.length ? `← Back (${STATE.nav.length})` : "← Back";
}

// Push the DOM controls back into agreement with STATE after a jump or a back.
function syncControls(){
  document.querySelectorAll("#tabs button[data-view]").forEach(x =>
    x.classList.toggle("active", x.dataset.view === STATE.view));
  document.querySelectorAll("#filter button").forEach(x =>
    x.classList.toggle("active", x.dataset.f === STATE.filter));
  document.getElementById("q").value = STATE.q;
  document.getElementById("range").value = STATE.range;
  applyViewChrome();
}

function setQuery(q){ STATE.q = q; STATE.qnorm = q.trim().toLowerCase(); }

function goToCompany(exch, ticker, name){
  pushNav("jump");
  STATE.view = "companies";
  setQuery(`${exch}:${ticker}`);
  STATE.filter = "all";           // a stale buy/sell filter could hide the target
  STATE.jump = {kind:"company", key:`${exch}:${ticker}`.toUpperCase(), label:name};
  syncControls();
  load();
}

function goToPerson(name){
  pushNav("jump");
  STATE.view = "insiders";
  setQuery(name);
  STATE.filter = "all";
  STATE.jump = {kind:"person", label:name};
  syncControls();
  load();
}

// The Companies tab is watchlist-gated while the Insiders tab spans everything
// scraped, so a jump can legitimately land on nothing. Say why instead of
// showing an empty feed.
function reportJump(){
  const j = STATE.jump;
  if (!j) return;
  STATE.jump = null;
  if (j.kind === "company"){
    const found = (STATE.data?.companies || []).some(
      c => `${c.exchange}:${c.ticker}`.toUpperCase() === j.key);
    if (!found) toast(`${j.label} isn't on your watchlist — add it to open its page.`);
  } else {
    const want = j.label.trim().toLowerCase();
    const found = (STATE.insiders?.insiders || []).some(
      p => (p.insider_name||"").trim().toLowerCase() === want);
    if (!found) toast(`No trades by ${j.label} in this period — try a wider time range.`);
  }
}

async function goBack(){
  if (!STATE.nav.length) return;
  const snap = STATE.nav.pop();
  STATE.navKind = "back";
  STATE.view = snap.view;
  setQuery(snap.q);
  STATE.filter = snap.filter;
  STATE.range = snap.range;
  syncControls();
  syncBackBtn();
  await load();
}

function toast(msg){
  let t = document.getElementById("toast");
  if (!t){ t = document.createElement("div"); t.id="toast"; t.className="toast"; document.body.appendChild(t); }
  t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(()=>t.classList.remove("show"), 2600);
}
