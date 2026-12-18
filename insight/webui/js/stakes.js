// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

function goToHolder(name){
  pushNav("jump");
  STATE.view = "stakes";
  STATE.stakeFocus = name;
  syncControls();
  load();
}

function renderStakes(){
  const d = STATE.stakes;
  if (!d) return;
  const holders = d.holders || [];
  const positions = holders.reduce((n, h) => n + (h.positions || []).length, 0);
  const latest = holders.reduce((d, h) => (h.period && h.period > d ? h.period : d), "");
  setStats(holders.length, "holders", positions, "positions", latest || "–", "latest quarter");
  document.getElementById("datameta").textContent = "quarter-end holdings, SEC 13F";
  document.getElementById("foot").textContent =
    "A holder is a firm or a person who files Form 13F. The number of shares is what they reported at the quarter end, not a trade. A bell uses the same alarm as an insider, and a followed holder joins the Graph.";
  const body = holders.map(renderHolder).join("");
  document.getElementById("feed").innerHTML = `
    <div class="stake-add">
      <input type="search" id="stake-q" placeholder="Filter filers, or type a name to add…"
        aria-label="Holder name" />
      <button id="stake-add" class="refresh-btn">Add</button>
      <button id="stake-refresh" class="refresh-btn">Refresh</button>
    </div>
    ${body || `<div class="nodata">No holdings saved yet. Click a filer below, or type the name on their SEC report.</div>`}
    <div class="filer-block">
      <p class="filer-head" id="filer-head"></p>
      <div class="filer-list" id="filer-list"></div>
    </div>`;
  const add = document.getElementById("stake-add");
  const box = document.getElementById("stake-q");
  const refresh = document.getElementById("stake-refresh");
  renderFilerNames("");
  if (add && box) add.addEventListener("click", () => postStake({name: box.value}));
  if (box){
    box.addEventListener("input", () => renderFilerNames(box.value));
    box.addEventListener("keydown", e => {
      if (e.key === "Enter") postStake({name: box.value});
    });
  }
  if (refresh) refresh.addEventListener("click", () => postStake({refresh: true}));
  const focus = STATE.stakeFocus;
  STATE.stakeFocus = "";
  if (focus){
    const row = [...document.querySelectorAll("[data-holder]")].find(el => el.dataset.holder === focus);
    if (row) row.scrollIntoView({block: "start"});
  }
}

function renderFilerNames(query){
  const head = document.getElementById("filer-head");
  const list = document.getElementById("filer-list");
  if (!head || !list) return;
  const d = STATE.stakes || {};
  const filers = d.filers || [];
  const period = d.filer_period ? `quarter ended ${d.filer_period}` : "latest quarter";
  const q = (query || "").trim().toLowerCase();
  const rows = q ? filers.filter(f => String(f.name).toLowerCase().includes(q)) : filers;
  head.textContent = filers.length
    ? `${rows.length} of ${filers.length} filers, ${period}. Click a name to save its holdings.`
    : "No filer list yet. Refresh reads every page of the SEC 13F search.";
  list.innerHTML = rows.map(f =>
    `<button type="button" class="filer-name" data-filer="${esc(f.name)}">${esc(f.name)}</button>`
  ).join("");
}

function renderHolder(h){
  const kind = h.entity_type === "institution" ? "institution" : "individual";
  const when = h.period ? `quarter ended ${esc(h.period)}` : "no report yet";
  const filed = h.filed ? `, filed ${esc(h.filed)}` : "";
  const rows = (h.positions || []).map(p => {
    const where = p.ticker ? `${p.exchange}:${p.ticker}` : (p.cusip || "");
    const open = p.ticker
      ? `<button class="xnav" data-exch="${esc(p.exchange)}" data-ticker="${esc(p.ticker)}" data-name="${esc(p.issuer_name)}">${esc(p.issuer_name)}</button>`
      : esc(p.issuer_name);
    return `<div class="stake-row"><span class="nm">${open}</span><span class="tk">${esc(where)}</span>
      <span class="sh">${fmtShares(p.shares)} sh</span><span class="val">${fmtMoney(p.value, "USD")}</span></div>`;
  }).join("");
  return `<section class="company" data-holder="${esc(h.name)}">
    <div class="company-head">
      <span class="name">${esc(h.name)}</span>
      <span class="badge ${kind}">${kind}</span>
      <span class="sub">${when}${filed} · ${(h.positions || []).length} positions</span>
      ${bellBtn("person", {name: h.name, label: h.name})}
      <button class="sedi-link" data-remove-holder="${esc(h.name)}">Remove</button>
    </div>
    ${rows ? `<div class="stake-list">${rows}</div>` : ""}
  </section>`;
}

async function postStake(body){
  const add = document.getElementById("stake-add");
  if (add) add.disabled = true;
  try {
    const r = await fetch("/api/stakes", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body),
    });
    const d = await r.json();
    STATE.stakes = d;
    toast(d.msg || (d.ok ? "Saved." : "Not saved."));
    render();
  } catch(e){
    toast("Stakes failed: " + e.message);
  }
}

/* ---- Chart tab -----------------------------------------------------------
   TradingView's free chart widget, framed in the page. The watchlist is the
   side list; gold, silver, platinum and oil sit above it. The widget itself
   still lets you type any other symbol. Their credit line stays visible. */

VIEWS.stakes = {
  what: "holders",
  async load(){ STATE.stakes = await getJson("/api/stakes"); },
  render: renderStakes,
};
