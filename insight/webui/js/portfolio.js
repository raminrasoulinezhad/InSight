// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/* ---- Portfolio tab --------------------------------------------------------
   The server computes, sorts and searches. In private mode it does not send the
   amounts at all, so nothing here has to remember to hide one. */

// What is chosen on the tab. It stays while another tab is open.
const PF = { data:null, slices:[], modes:["Holdings", "Accounts"], modeNames:[],
             ticked:null,   // account ids, or null for all of them
             q:"", sort:"value", desc:true, asked:{rows:0, charts:0},
             job:{}, timer:null, otp:"", answered:"", settings:null };

// [what the server sorts by, heading, a number, what a short heading means]
const PF_COLUMNS = [["", "#", true], ["symbol", "Symbol"], ["name", "Name"], ["sector", "Sector"],
  ["class", "Class"], ["quantity", "Quantity", true], ["value", "Value", true],
  ["allocation", "Allocation", true, "Share of the ticked accounts together"],
  ["gap", "52w gap", true, "How far the price is below its highest of the last 52 weeks"],
  ["price", "Price", true, "Of one unit, in its own currency"],
  ["cost", "Avg cost", true, "Average paid for one unit, and the change since"],
  ["accounts", "Accounts", false, "Which accounts hold it"],
  ["tax", "Tax fit", false, "How its income is taxed, and how much a tax-sheltered account helps"]];
const PF_GROUPS = ["TFSA", "RRSP", "FHSA", "Margin & Cash", "Other"];
const PF_HIDDEN = `<span class="pf-hidden" title="Numbers are hidden">•••</span>`;
const pfShown = text => text == null ? PF_HIDDEN : esc(text);

/* ---- drawing ---- */

// An account group keeps its colour everywhere. Past eight parts colours would
// repeat, so the rest are grey and the list beside the chart tells them apart.
function pfColour(mode, label, i){
  if (mode === "Accounts") i = PF_GROUPS.indexOf(label);
  else if (mode === "Gain or loss")
    return `var(${{"In profit":"--buy", "At a loss":"--sell", "About flat":"--muted"}[label] || "--line"})`;
  else if (label === "Other" || label === "Others") i = -1;
  return i >= 0 && i < 8 ? `var(--pie-${i + 1})` : "var(--muted)";
}

// Each part is a dash on a circle whose way round is 100. `hole` makes a donut.
function pfPie(parts, label, hole){
  const r = 15.9155, gap = parts.length > 1 ? .6 : 0;
  let at = 0;
  const arcs = parts.map((p, i) => {
    const size = Number(p.fraction) * 100, from = at, drawn = Math.max(size - gap, .2);
    at += size;
    return `<circle data-i="${i}" r="${hole ? r : r / 2}" cx="21" cy="21" pathLength="100"
      stroke-dasharray="${drawn.toFixed(2)} ${(100 - drawn).toFixed(2)}" stroke-dashoffset="${(25 - from).toFixed(2)}"
      style="stroke:${p.colour}; stroke-width:${hole ? 7 : r}"></circle>`;
  }).join("");
  return `<svg class="pf-pie" viewBox="0 0 42 42" role="img" aria-label="${esc(label)}"><title>${esc(label)}</title>${arcs}</svg>`;
}

const pfPercent = fraction => (Number(fraction) * 100).toFixed(1) + "%";

function pfDonut(which, mode, names, slices){
  const parts = slices.map((s, i) => ({...s, colour: pfColour(mode, s.label, i)}));
  return `<label class="pf-mode">Split by <select data-donut="${which}">${names.map(n =>
      `<option${n === mode ? " selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
    ${parts.length ? `<div class="pf-split">
      <div class="pf-ring">${pfPie(parts, `${mode}, as listed beside it`, true)}<output></output></div>
      <ul class="pf-legend">${parts.map((p, i) => `<li data-i="${i}"><i style="background:${p.colour}"></i>
        <span>${esc(p.label)}${p.detail ? ` <small>${esc(p.detail)}</small>` : ""}</span>
        <b>${pfPercent(p.fraction)}</b></li>`).join("")}</ul>
    </div>` : `<p class="nodata">Nothing to show.</p>`}`;
}

// The chart address names the listing: ".../chart/TSX:PNE/". A US one has no
// exchange in it, and TradingView finds those by ticker.
function pfChartSymbol(url){
  const m = /^https:\/\/stockanalysis\.com\/chart\/([^/?#]+)\/$/.exec(url || "");
  try { return m ? decodeURIComponent(m[1]) : ""; } catch { return ""; }
}

function pfRow(r){
  const also = r.listings.filter(s => s !== r.symbol);
  const symbol = esc(r.symbol) + (also.length ? ` <small>${esc(also.join(", "))}</small>` : "");
  const mix = r.accounts.map(a => ({fraction: a.fraction, colour: pfColour("Accounts", a.bucket)}));
  const said = r.accounts.map(a => `${a.bucket} ${Math.round(a.fraction * 100)}%`).join(", ");
  const cells = [
    r.rank,
    pfChartSymbol(r.chart_url)
      ? `<button class="pf-symbol" data-chart="${esc(r.chart_url)}" title="Price chart">${symbol}</button>`
      : `<b>${symbol}</b>`,
    esc(r.name || "—"), `<span title="${esc(r.sector.name)}">${esc(r.sector.text)}</span>`, esc(r.asset_class), pfShown(r.quantity),
    pfShown(r.value && r.value.text), esc(r.allocation.text), esc(r.high_52w_gap), pfShown(r.price),
    (r.avg_cost && r.avg_cost.partial
      ? `<span title="Some of it has no cost on record, so this covers only the rest">${esc(r.avg_cost.text)}</span>`
      : pfShown(r.avg_cost && r.avg_cost.text)) + (r.gain ? ` <span class="pf-gain ${
      r.gain.startsWith("-") ? "down" : "up"}" title="Change from what was paid">${esc(r.gain)}</span>` : ""),
    mix.length ? `${pfPie(mix, said)} <small>${esc(r.accounts[0].bucket)}${mix.length > 1 ? " +" + (mix.length - 1) : ""}</small>` : "—",
    `<button class="pf-tax" data-tip="${esc(r.tax_fit.detail.join("\n"))}" aria-haspopup="dialog">${esc(r.tax_fit.text)}</button>`,
  ];
  return `<tr>${cells.map((c, i) => `<td class="c-${PF_COLUMNS[i][0] || "rank"}${
    PF_COLUMNS[i][2] ? " t-num" : ""}">${c}</td>`).join("")}</tr>`;
}

function pfTable(rows, sort, desc){
  const head = PF_COLUMNS.map(([key, name, number, means]) => {
    const on = key && key === sort;
    const label = key ? `<button data-sort="${key}">${name}<span aria-hidden="true">${on ? (desc ? " ↓" : " ↑") : ""}</span></button>` : name;
    return `<th scope="col"${means ? ` title="${means}"` : ""}${number ? ` class="t-num"` : ""}${on ? ` aria-sort="${desc ? "descending" : "ascending"}"` : ""}>${label}</th>`;
  }).join("");
  return `<table class="txn-table pf-table"><thead><tr>${head}</tr></thead><tbody>${rows.map(pfRow).join("")}</tbody></table>`;
}

function pfPeople(people, ticked){
  const box = (attrs, on, name, cls) =>
    `<label class="${cls}"><input type="checkbox" ${attrs}${on ? " checked" : ""}> ${esc(name)}</label>`;
  return people.map(p => {
    const on = p.accounts.filter(a => !ticked || ticked.has(a.id)).length;
    const some = on > 0 && on < p.accounts.length;
    return box(`data-person="${esc(p.id)}"${some ? ` data-some="1"` : ""}`, on && !some, p.name, "pf-person") +
      p.accounts.map(a => box(`data-account="${esc(a.id)}"`, !ticked || ticked.has(a.id), a.label, "pf-account")).join("");
  }).join("") + `<p class="settings-hint">With nothing ticked, everything counts.</p>`;
}

function pfFreshness(f){
  const when = f.as_of ? new Date(f.as_of).toLocaleString([], {dateStyle:"medium", timeStyle:"short"}) : "";
  const rate = `1 USD = ${f.usd_cad} CAD${f.guessed_rate ? " (estimate)" : ""}`;
  if (f.demo) return `<b>An invented example, not your money.</b>
    <button class="sedi-link" data-pf="logins">Add your brokers</button>`;
  if (!when) return "No balances yet. Press Refresh balances.";
  const old = (f.behind || []).map(b => `<br><b class="pf-error">${esc(b)}</b>`).join("");
  return esc(`${f.saved ? "Cached data from" : "Fetched"} ${when} · ${rate}`) + old;
}

function pfJob(j){
  if (!j.running) return j.error ? `<p class="pf-error" role="alert">${esc(j.error)}</p>` : "";
  const pct = progressPercent(j.done, j.total);
  return `<p class="meta" role="status">${esc(j.label || "Fetching balances…")}</p>
    <div class="progress${pct ? "" : " indeterminate"}" role="progressbar" aria-label="Balances"
      aria-valuemin="0" aria-valuemax="100"${pct ? ` aria-valuenow="${pct}"` : ""}>
      <div class="progress-fill" style="${pct ? `width:${pct}%` : ""}"></div></div>`;
}

function pfPaint(){
  const d = PF.data, put = (id, html) => { document.getElementById(id).innerHTML = html; };
  put("pf-fresh", pfFreshness(d.freshness));
  put("pf-kpis", d.kpis.map(k => `<div class="pf-kpi"><span>${esc(k.title)}</span><b>${pfShown(k.value)}</b>
    <small>${esc(k.subtitle)}</small></div>`).join(""));
  put("pf-people", pfPeople(d.people, PF.ticked));
  document.querySelectorAll("#pf-people [data-some]").forEach(b => { b.indeterminate = true; });
  PF.slices.forEach((s, i) => put(`pf-donut-${i}`, pfDonut(i, PF.modes[i], PF.modeNames, s)));
  put("pf-rows", d.rows.length ? pfTable(d.rows, PF.sort, PF.desc)
    : `<p class="nodata">${PF.q ? "No holding matches." : "No holdings."}</p>`);
  const hide = document.getElementById("pf-private");
  hide.textContent = d.private ? "Show numbers" : "Hide numbers";
  hide.setAttribute("aria-pressed", d.private);
  document.querySelectorAll("[data-report]").forEach(b => { b.disabled = d.private; });
  pfPaintJob();
}

// By itself: once a second, and a whole repaint would take the focus each time.
function pfPaintJob(){
  if (!PF.data || !document.getElementById("pf")) return;
  document.getElementById("pf-job").innerHTML = pfJob(PF.job);
  document.getElementById("pf-refresh").disabled = !!PF.job.running || PF.data.freshness.demo;
}

function renderPortfolio(){
  if (!PF.data) return;
  document.getElementById("datameta").textContent = "your own holdings";
  document.getElementById("foot").textContent = "Balances come from your brokers and are kept encrypted on this computer. Estimates are not advice.";
  // Drawn once: a repaint must not take the cursor out of the search box.
  if (!document.getElementById("pf")) document.getElementById("feed").innerHTML = `<div id="pf" class="pf">
    <div class="pf-bar">
      <button class="btn" id="pf-refresh" data-pf="refresh">Refresh balances</button>
      <button class="refresh-btn" id="pf-private" data-pf="private"
        title="For working where others can see the screen. Percentages stay."></button>
      <button class="refresh-btn" data-report="pdf">PDF report</button>
      <button class="refresh-btn" data-report="markdown">Text report</button>
      <span class="meta" id="pf-fresh"></span>
    </div>
    <div id="pf-job"></div>
    <div class="pf-kpis" id="pf-kpis"></div>
    <div class="pf-body">
      <details class="pf-side"${matchMedia("(max-width:720px)").matches ? "" : " open"}>
        <summary>People and accounts</summary><div id="pf-people"></div></details>
      <div class="pf-main">
        <div class="pf-donuts"><section class="panel" id="pf-donut-0"></section><section class="panel" id="pf-donut-1"></section></div>
        <div id="pf-divider" role="separator" tabindex="0" aria-orientation="horizontal" aria-label="Size of the charts"
          aria-valuemin="${PF_SIZES[0]}" aria-valuemax="${PF_SIZES[1]}" title="Drag, or use the up and down keys"></div>
        <div class="pf-find">
          <input type="search" id="pf-q" value="${esc(PF.q)}" aria-label="Search holdings"
            placeholder="Search, or try  sector: energy class: etf" />
          <select id="pf-sort" aria-label="Sort by">${PF_COLUMNS.filter(c => c[0]).map(([key, name]) =>
            `<option value="${key}"${key === PF.sort ? " selected" : ""}>By ${name.toLowerCase()}</option>`).join("")}</select>
        </div>
        <div class="txn-table-wrap pf-wrap" id="pf-rows"></div>
      </div>
    </div></div>`;
  pfResize(Number(localStorage.getItem("insight.pf.size")) || 150);
  pfPaint();
}

/* ---- asking the server ---- */

// The server's own words are the error, so one is never shown as an empty portfolio.
async function pfAsk(path, body, method = body ? "POST" : "GET"){
  const r = await fetch("/api/portfolio" + path, {method,
    ...(body ? {headers:{"Content-Type":"application/json"}, body: JSON.stringify(body)} : {})});
  const d = await r.json();
  if (d.ok === false || d.error) throw Object.assign(new Error(d.msg || d.error), {status: r.status});
  return d;
}

const pfAccounts = () => PF.ticked ? [...PF.ticked].join(",") : "";

// A search or a sort asks only for the rows. Each kind is numbered by itself, so that
// a newer question for rows does not throw away the charts still on their way.
async function pfFetch({rowsOnly} = {}){
  const accounts = pfAccounts(), rows = ++PF.asked.rows, chart = rowsOnly ? 0 : ++PF.asked.charts;
  const [d, ...charts] = await Promise.all([
    pfAsk("?" + new URLSearchParams({accounts, q: PF.q, sort: PF.sort, dir: PF.desc ? "desc" : "asc"})),
    ...(rowsOnly ? [] : PF.modes.map(mode => pfAsk("/slices?" + new URLSearchParams({mode, accounts})))),
  ]);
  if (rows === PF.asked.rows) PF.data = d;
  if (chart && chart === PF.asked.charts){
    PF.slices = charts.map(c => c.slices);
    PF.modeNames = charts[0].modes;
  }
}

async function pfReload(opts){
  try { await pfFetch(opts); }
  catch(e){
    toast(e.message);
    if (!PF.data && STATE.view === "portfolio")
      document.getElementById("feed").innerHTML = `<div class="nodata">${esc(e.message)}</div>`;
    return;
  }
  if (STATE.view === "portfolio") renderPortfolio();
}

function pfSortBy(key, desc){
  PF.sort = key; PF.desc = desc;
  return pfReload({rowsOnly:true});
}

async function pfHide(on, passphrase = ""){
  await pfAsk("/private", {on, passphrase});
  pfNews.postMessage("");
  await pfForget();
}

// Everything drawn or remembered goes first: should the reload fail, or take a while,
// no number may stay on the screen. The other windows do the same.
async function pfForget(){
  PF.data = PF.settings = null;
  const taxes = settingsOpen() && STATE.settingsPage === "taxes";
  if (taxes) renderSettings();
  if (STATE.view === "portfolio") document.getElementById("feed").innerHTML = `<div class="nodata">Loading…</div>`;
  await pfReload();
  if (taxes) loadPfSettings();
}
const pfNews = new BroadcastChannel("insight-portfolio");
pfNews.onmessage = pfForget;

async function pfReport(format){
  const r = await fetch("/api/portfolio/report", {method:"POST",
    headers:{"Content-Type":"application/json"}, body: JSON.stringify({format, accounts: pfAccounts()})});
  if (!r.ok) return toast((await r.json()).msg || "Could not make the report.");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await r.blob());
  a.download = /filename="([^"]+)"/.exec(r.headers.get("Content-Disposition"))[1];
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}

/* ---- refreshing, and the code a login may ask for ---- */

async function pfRefresh(){
  const r = await fetch("/api/portfolio/refresh", {method:"POST"});
  if (!r.ok && r.status !== 409) toast((await r.json()).msg || "Could not start.");
  PF.job = {running:true};
  pfPaintJob();
  pfPoll();
}

// Runs on every tab while a refresh does: the code dialog must find the person.
async function pfPoll(){
  const was = PF.job.running;
  try { PF.job = await (await fetch("/api/portfolio/refresh/status", {poll:true})).json(); }
  catch {
    if (was) PF.timer = setTimeout(pfPoll, 3000);   // a code may still be asked for
    return;
  }
  pfAskCode(PF.job.needs_otp);
  clearTimeout(PF.timer);
  if (PF.job.running) PF.timer = setTimeout(pfPoll, 1000);
  pfPaintJob();
  if (was && !PF.job.running) await pfReload();
}

const pfOtpOpen = () => !document.getElementById("pf-otp").classList.contains("hidden");

function pfAskCode(ask){
  const id = ask ? ask.id : "";
  if (id === PF.answered && id) return;
  if (id === PF.otp) return;        // the same question: leave what is being typed
  PF.otp = id;
  const box = document.getElementById("pf-otp");
  box.classList.toggle("hidden", !id);
  if (!id){
    if (PF.otpOpener && PF.otpOpener.isConnected) PF.otpOpener.focus();
    return;
  }
  PF.otpOpener = document.activeElement;
  document.getElementById("pf-otp-who").textContent = `${ask.person}'s ${ask.login} login asks for the code it just sent or the one in the authenticator app.`;
  document.getElementById("pf-otp-msg").textContent = "";
  const code = document.getElementById("pf-otp-code");
  code.value = "";
  code.focus();
}

// An empty code gives up on this login.
async function pfAnswer(code){
  const id = PF.otp;
  try { await pfAsk("/otp", {id, code}); }
  catch(e){
    // 409: that question is gone. Anything else can be typed again.
    if (e.status !== 409){ document.getElementById("pf-otp-msg").textContent = e.message; return; }
    toast(e.message);
  }
  PF.answered = id;
  pfAskCode(null);
}

document.getElementById("pf-otp").addEventListener("submit", e => {
  e.preventDefault();
  const code = document.getElementById("pf-otp-code").value.trim();
  if (code) pfAnswer(code);
  else document.getElementById("pf-otp-msg").textContent = "Type the code first.";
});
document.getElementById("pf-otp-cancel").addEventListener("click", () => pfAnswer(""));

/* ---- what is clicked and typed on the tab ---- */

function pfTick(box){
  const all = PF.data.people.flatMap(p => p.accounts.map(a => a.id));
  const ticked = new Set(PF.ticked || all);
  const ids = box.dataset.account ? [box.dataset.account]
    : PF.data.people.find(p => p.id === box.dataset.person).accounts.map(a => a.id);
  ids.forEach(id => box.checked ? ticked.add(id) : ticked.delete(id));
  PF.ticked = all.every(id => ticked.has(id)) ? null : ticked;
}

function pfTip(button){
  const tip = document.getElementById("pf-tip"), at = button.getBoundingClientRect();
  tip.textContent = button.dataset.tip;
  tip.showPopover();
  tip.style.left = Math.max(8, Math.min(at.left, innerWidth - tip.offsetWidth - 8)) + "px";
  tip.style.top = (at.bottom + tip.offsetHeight + 8 < innerHeight ? at.bottom + 4
    : Math.max(8, at.top - tip.offsetHeight - 4)) + "px";
  tip.focus();
}

const pfFeed = document.getElementById("feed");
pfFeed.addEventListener("click", e => {
  const b = e.target.closest("#pf button");
  if (!b) return;
  const {pf, sort, chart, report, tip} = b.dataset;
  if (pf === "refresh") pfRefresh();
  if (pf === "logins") pfOpenSettings();
  // Showing again may take the passphrase, which Settings asks for.
  if (pf === "private"){
    if (PF.data.private && (STATE.security || {}).passphrase) pfOpenSettings();
    else pfHide(!PF.data.private).then(() => document.getElementById("pf-private")?.focus(), err => toast(err.message));
  }
  // A new column starts with its largest, or at A.
  if (sort) pfSortBy(sort, sort === PF.sort ? !PF.desc : !!PF_COLUMNS.find(c => c[0] === sort)[2])
    .then(() => document.querySelector(`[data-sort="${sort}"]`)?.focus());
  if (chart) openChart(pfChartSymbol(chart), chart);
  if (report) pfReport(report).catch(err => toast(err.message));
  if (tip) pfTip(b);
});
pfFeed.addEventListener("change", e => {
  const el = e.target;
  if (el.dataset.account || el.dataset.person){
    const again = el.dataset.account ? `[data-account="${CSS.escape(el.dataset.account)}"]`
      : `[data-person="${CSS.escape(el.dataset.person)}"]`;
    pfTick(el);
    pfReload().then(() => document.querySelector(again)?.focus());
  }
  if (el.dataset.donut){
    const which = el.dataset.donut;
    PF.modes[which] = el.value;
    pfReload().then(() => document.querySelector(`[data-donut="${which}"]`)?.focus());
  }
  if (el.id === "pf-sort") pfSortBy(el.value, !!PF_COLUMNS.find(c => c[0] === el.value)[2]);
});
let pfTyping = null;
pfFeed.addEventListener("input", e => {
  if (e.target.id !== "pf-q") return;
  PF.q = e.target.value;
  clearTimeout(pfTyping);
  pfTyping = setTimeout(() => pfReload({rowsOnly:true}), 120);
});
// Pointing at a part, or at its name, marks both and puts it in the middle.
function pfPoint(e){
  const split = e.target.closest(".pf-split");
  if (!split) return;
  const at = e.type === "mouseover" ? e.target.closest("[data-i]") : null;
  split.querySelectorAll("[data-i]").forEach(el => el.classList.toggle("on", !!at && el.dataset.i === at.dataset.i));
  split.classList.toggle("pointing", !!at);
  const row = at && split.querySelector(`li[data-i="${at.dataset.i}"]`);
  split.querySelector("output").textContent = row
    ? `${row.querySelector("span").textContent.trim()}\n${row.querySelector("b").textContent}` : "";
}
pfFeed.addEventListener("mouseover", pfPoint);
pfFeed.addEventListener("mouseout", pfPoint);

// The line under the charts gives their room to the table, or takes it back.
const PF_SIZES = [60, 420];
function pfResize(size){
  size = Math.round(Math.max(PF_SIZES[0], Math.min(PF_SIZES[1], size)));
  document.getElementById("pf").style.setProperty("--pf-size", size + "px");
  document.getElementById("pf-divider").setAttribute("aria-valuenow", size);
  localStorage.setItem("insight.pf.size", size);
}
const pfSize = () => Number(document.getElementById("pf-divider").getAttribute("aria-valuenow"));
let pfDrag = null;
pfFeed.addEventListener("pointerdown", e => {
  if (e.target.id !== "pf-divider") return;
  e.target.setPointerCapture(e.pointerId);
  pfDrag = {y: e.clientY, size: pfSize()};
});
pfFeed.addEventListener("pointermove", e => { if (pfDrag) pfResize(pfDrag.size + e.clientY - pfDrag.y); });
for (const over of ["pointerup", "pointercancel"]) pfFeed.addEventListener(over, () => { pfDrag = null; });
pfFeed.addEventListener("keydown", e => {
  const step = {ArrowUp:-20, ArrowDown:20}[e.key];
  if (e.target.id !== "pf-divider" || !step) return;
  e.preventDefault();
  pfResize(pfSize() + step);
});

// A second Ctrl+F, from inside the box, is the browser's own search.
document.addEventListener("keydown", e => {
  const box = document.getElementById("pf-q");
  if (STATE.view !== "portfolio" || !box || box === document.activeElement) return;
  if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "f") return;
  if (document.querySelector(".modal:not(.hidden)")) return;
  e.preventDefault();
  box.focus();
  box.select();
});

/* ---- its settings pages: logins, currency, hiding, import; and taxes ---- */

function pfOpenSettings(page = "portfolio"){
  openSettings(page);
  return loadPfSettings();
}

async function loadPfSettings(){
  try {
    const [settings, {people}] = await Promise.all([pfAsk("/settings"), pfAsk("/people")]);
    PF.settings = {...settings, people};
  } catch(e){ PF.settings = {problem: e.message}; }
  if (["portfolio", "taxes"].includes(STATE.settingsPage)) renderSettings();
}

function pfPersonForm(p){
  const id = esc(p.id), field = (name, label, type, value, hint) => `<div class="frow">
    <label for="pf-${name}-${id}">${label}</label><input type="${type}" id="pf-${name}-${id}" name="${name}"
      value="${esc(value)}" placeholder="${esc(hint)}" autocomplete="${type === "password" ? "new-password" : "off"}" spellcheck="false"></div>`;
  return `<form class="panel" data-person="${id}" autocomplete="off">
    <h3>${p.id ? esc(p.name) : "Add a person"}</h3>
    ${field("name", "Name", "text", p.name || "", "")}
    ${field("email", "Wealthsimple email", "email", p.email || "", "Leave empty without Wealthsimple")}
    ${field("password", "Wealthsimple password", "password", "", p.email ? "Saved. Type a new one to replace it" : "")}
    ${field("questrade", "Questrade token", "password", "", p.questrade ? "Saved. Paste a new one to replace it" : "From Questrade's API centre")}
    <div class="frow"><button class="btn" type="submit">Save</button>
      ${p.questrade ? `<button class="btn ghost" type="button" data-pf-drop="questrade">Remove Questrade</button>` : ""}
      ${p.id ? `<button class="btn ghost" type="button" data-pf-drop="person">Remove ${esc(p.name)}</button>` : ""}</div>
  </form>`;
}

function pfLoginsPage(){
  const s = PF.settings;
  if (!s) return `<p class="settings-hint">Loading…</p>`;
  if (s.problem) return `<p class="settings-hint">${esc(s.problem)}</p>`;
  const ask = s.private && (STATE.security || {}).passphrase;
  return `
    <p class="settings-hint">Logins are encrypted and stay on this computer. InSight only reads
      balances. It never trades. It sends a login only to its broker. Wealthsimple has no official
      way in for programs: this one can stop working when they change theirs.</p>
    <p class="settings-hint" id="pf-said" role="status"></p>
    <div class="panel">
      <div class="frow"><label for="pf-currency">Show amounts in</label>
        <select id="pf-currency">${s.currencies.map(c => `<option${c === s.currency ? " selected" : ""}>${esc(c)}</option>`).join("")}</select></div>
      <form class="frow" data-pf-hide="${s.private ? "off" : "on"}"><label for="pf-pass">Numbers are ${s.private ? "hidden" : "shown"}</label>
        ${ask ? `<input type="password" id="pf-pass" placeholder="Passphrase" autocomplete="current-password">` : ""}
        <button class="btn ghost" type="submit">${s.private ? "Show numbers" : "Hide numbers"}</button></form>
    </div>
    ${s.people.map(pfPersonForm).join("")}
    ${pfPersonForm({id:""})}
    <form class="panel" data-pf-import="look">
      <h3>Bring in MoneyTor</h3>
      <p class="hint">Copies its logins and last balances. MoneyTor's files stay as they are.</p>
      <div class="frow"><label for="pf-folder">MoneyTor's folder</label>
        <input type="text" id="pf-folder" placeholder="/path/to/moneytor" spellcheck="false">
        <button class="btn" type="submit">Look</button></div>
    </form>`;
}

function pfTaxesPage(){
  const s = PF.settings;
  if (!s) return `<p class="settings-hint">Loading…</p>`;
  if (s.problem) return `<p class="settings-hint">${esc(s.problem)}</p>`;
  if (!s.tax) return `<p class="settings-hint">Income ranges are hidden with the numbers. Show the numbers on the Portfolio page first.</p>`;
  return `<p class="settings-hint">Each person's taxable income (${esc(s.tax_table)}) lets the Tax fit column say
      what sheltering a holding is worth. It is an estimate, not tax advice.</p>
    <p class="settings-hint" id="pf-said" role="status"></p>
    <div class="panel">${s.tax.map(t => `<div class="frow"><label for="pf-range-${esc(t.id)}">${esc(t.name)}</label>
      <select id="pf-range-${esc(t.id)}" data-pf-range="${esc(t.id)}"><option value="">Not chosen</option>${s.tax_ranges.map(r =>
        `<option value="${esc(r.key)}"${r.key === t.range ? " selected" : ""}>${esc(r.label)}</option>`).join("")}</select></div>`).join("")}</div>`;
}

// Saves, shows the page again, and says how it went. A refusal leaves the page as
// it is, with what was typed, and so does `keep`.
async function pfSave(work, keep){
  const say = (text, bad) => {
    const p = document.getElementById("pf-said");
    if (p){ p.textContent = text; p.classList.toggle("bad", !!bad); }
  };
  say("Working…");
  try {
    const d = await work();
    if (!d) return say("Nothing was changed.");
    if (!keep) await loadPfSettings();
    say(d.msg || "Saved.");
    if (STATE.view === "portfolio") await pfReload();
  } catch(e){ say(e.message, true); }
}

async function pfImport(folder){
  const {found} = await pfAsk("/import", {folder});
  if (!confirm(`Found: ${found.join(", ")}.\n\nClose MoneyTor first. Afterwards refresh only in InSight: a Questrade token works once, so the first refresh here ends MoneyTor's.\n\nCopy them?`)) return null;
  return pfAsk("/import", {folder, go:true});
}

const pfPane = document.getElementById("settings-pane");
pfPane.addEventListener("submit", e => {
  e.preventDefault();
  const form = e.target, v = name => form.elements[name].value;
  if (form.dataset.pfImport) return pfSave(() => pfImport(form.querySelector("#pf-folder").value));
  if (form.dataset.pfHide) return pfSave(async () => {
    const pass = form.querySelector("#pf-pass");
    await pfHide(form.dataset.pfHide === "on", pass ? pass.value : "");
    return {msg: form.dataset.pfHide === "on" ? "Hidden." : "Shown."};
  });
  if (form.dataset.person !== undefined) pfSave(() => pfAsk("/people", {
    id: form.dataset.person, name: v("name"), email: v("email").trim(), password: v("password"),
    questrade: v("questrade").trim() || null}));   // null leaves it as it was
});
pfPane.addEventListener("click", e => {
  const drop = e.target.dataset.pfDrop;
  if (!drop) return;
  const id = e.target.closest("form").dataset.person;
  const p = PF.settings.people.find(x => x.id === id);
  if (!confirm(drop === "person" ? `Remove ${p.name}, with the logins and balances?` : `Remove ${p.name}'s Questrade login?`)) return;
  pfSave(() => drop === "person" ? pfAsk("/people?id=" + encodeURIComponent(id), null, "DELETE")
    : pfAsk("/people", {id, name: p.name, questrade: ""}));
});
pfPane.addEventListener("change", e => {
  if (e.target.id === "pf-currency") pfSave(() => pfAsk("/settings", {currency: e.target.value}), true);
  const who = e.target.dataset.pfRange;
  if (who) pfSave(() => pfAsk("/settings", {tax: {[who]: e.target.value || null}}));
});

VIEWS.portfolio = { what: "your portfolio", load: () => pfFetch(), render: renderPortfolio };
