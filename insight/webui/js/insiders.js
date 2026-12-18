// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/* ---- People tab: same records, grouped by insider across companies ---- */
function insiderMatchesQuery(p){
  const q = STATE.qnorm;
  if (!q) return true;
  return p._hay.includes(q);
}

function renderPersonCompany(c){
  const total = (c.buy_value||0) + (c.sell_value||0);
  const buyPct = total ? (c.buy_value/total*100) : (c.buy_count? 100:0);
  const sellPct = total ? (c.sell_value/total*100) : (c.sell_count?100:0);
  const cur = c.currency || "";
  return `
  <div class="card">
    <div class="who">
      <button class="xnav xnav-co" data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}"
        data-name="${esc(c.issuer_name)}" title="Open ${esc(c.issuer_name)} on the Companies tab">
        <span class="nm">${esc(c.issuer_name)}</span>
        <span class="role">${esc(c.exchange)}:${esc(c.ticker)}</span>
      </button>
    </div>
    <div class="bar">
      <div class="b" style="width:${buyPct}%"></div>
      <div class="s" style="width:${sellPct}%"></div>
    </div>
    <div class="counts">
      <span class="chip buy"><span class="n">${c.buy_count}</span> buys</span>
      <span class="chip sell"><span class="n">${c.sell_count}</span> sells</span>
      <span class="chip"><span class="n">${c.txn_count}</span> txns</span>
    </div>
    <div class="amounts">
      <div class="amt buy">
        <div class="lbl">Bought</div>
        <div class="val">${fmtMoney(c.buy_value, cur)}</div>
        <div class="sh">${fmtShares(c.buy_shares)} sh</div>
        ${c.avg_buy_price!=null ? `<div class="sh">avg ${fmtPrice(c.avg_buy_price, cur)}/sh</div>` : ""}
      </div>
      <div class="amt sell">
        <div class="lbl">Sold</div>
        <div class="val">${fmtMoney(c.sell_value, cur)}</div>
        <div class="sh">${fmtShares(c.sell_shares)} sh</div>
        ${c.avg_sell_price!=null ? `<div class="sh">avg ${fmtPrice(c.avg_sell_price, cur)}/sh</div>` : ""}
      </div>
    </div>
    <div class="foot">
      <span>net ${c.net_value>=0?'+':''}${fmtMoney(c.net_value, cur)}</span>
      <span>latest ${esc(c.latest_date||"—")}</span>
    </div>
  </div>`;
}

function renderPerson(p){
  if (!boxMatchesFilter(p) || !insiderMatchesQuery(p)) return "";
  const kind = p.entity_type === "institution" ? "institution" : "individual";
  const roles = (p.roles||[]).join(", ") || "—";
  const cur = p.currency || "";
  const nCo = p.company_count === 1 ? "1 company" : `${p.company_count} companies`;
  return `
  <section class="company">
    <div class="company-head">
      <span class="name">${nameHtml(p.insider_name)}</span>
      <span class="badge ${kind}">${kind}</span>
      <button class="sedi-link" data-nick="${esc(p.insider_name)}"
        title="${nickOf(p.insider_name) ? "Change the name you know this insider by" : "Add the name you know this insider by, like the owner of a holding company"}">✎ Nickname</button>
      <span class="sub">${esc(roles)} · ${nCo} · ${p.txn_count} txns${p.latest_date? " · latest "+esc(p.latest_date) : ""}
        · net ${p.net_value>=0?'+':''}${fmtMoney(p.net_value, cur)}</span>
      ${bellBtn("person", {name:p.insider_name, label:p.insider_name})}
      ${sediFindBtn(p)}
    </div>
    <div class="grid">${p.companies.map(renderPersonCompany).join("")}</div>
  </section>`;
}

// Individuals only. The lookup drives SEDI's "Insider family name" search, which
// is the wrong field for a fund or holding company — those file under "Insider
// company name" instead, so offering the button there would just return nothing.
function sediFindBtn(p){
  const name = p.insider_name;
  // Institutions too: a fund or holding company is searched by company name.
  if (!name || name === "Unknown") return "";
  return `<button class="sedi-link" data-find-insider="${esc(name)}"
    title="Ask SEDI and the SEC which companies this insider has filed against, including ones not on your watchlist. Runs a minimized browser that pops up if a CAPTCHA needs solving.">⛏ Find companies</button>`;
}

function renderInsiders(){
  const d = STATE.insiders;
  if (!d){ return; }
  setStats(d.total_insiders, "insiders",
           d.total_transactions, "transactions",
           d.total_companies, "companies traded");
  setMeta(d);
  syncUnalarmedBtn();
  if (STATE.unalarmed){
    const rows = unalarmedInsiders(d.insiders, STATE.alarmKeys, STATE.qnorm);
    document.getElementById("feed").innerHTML = rows.length
      ? quietListHtml("person", rows)
      : `<p class="quiet-head">${STATE.qnorm
        ? "No insiders match your filter."
        : "Everyone on this page is set to notify you."}</p>`;
    return;
  }
  const html = d.insiders.map(renderPerson).join("");
  document.getElementById("feed").innerHTML = suggestionsBox() +
    (html.trim() ? html : `<div class="nodata">No insiders match your filter.</div>`);
}

/* ---- companies the followed insiders trade, not on the watchlist ---- */
// Filled by Fetch all's SEDI search for every insider with a 🔔 alarm (and by
// ⛏ Find companies). The point is to suggest companies to add, so it lists only
// those not on the watchlist, most recently active first.
async function loadSuggestions(){
  try {
    const d = await (await fetch("/api/insider-finds")).json();
    STATE.suggestions = d.suggestions || [];
    STATE.unmatched = d.unmatched || [];
  } catch(e){ STATE.suggestions = STATE.suggestions || []; }
}

function suggestionsBox(){
  const rows = STATE.suggestions || [];
  if (!rows.length) return "";
  // + Add leads the row: long legal names ("... (formerly ...)") widen the
  // table, and a button at the far end slid out of view behind a scrollbar.
  const body = rows.map(r => `<tr>
      <td><button class="add-btn" data-add-exch="${esc(r.exchange)}"
        data-add-ticker="${esc(r.ticker)}" data-add-name="${esc(r.issuer_name)}">+ Add</button></td>
      <td class="suggest-name">${esc(r.issuer_name)}</td>
      <td>${esc(r.exchange)}:${esc(r.ticker)}</td>
      <td class="suggest-name">${r.insiders.map(esc).join(", ")}</td>
      <td class="t-num">${r.txn_count}</td>
      <td>${esc(r.latest_date || "—")}</td>
    </tr>`).join("");
  const noun = rows.length === 1 ? "company" : "companies";
  const lost = STATE.unmatched || [];
  // Usually renamed companies: SEDI keeps the name they filed under, so no
  // listing matches it. Shown, so a follow is never silently incomplete.
  const lostLine = lost.length
    ? `<p class="find-msg">Not matched to a listing (often renamed since they filed), so add
        these by name if you want them: ${lost.map(u =>
          `${esc(u.issuer_name)} <span class="muted-cell">(${u.insiders.map(esc).join(", ")})</span>`
        ).join("; ")}.</p>`
    : "";
  return `<details class="suggest-box" ${STATE.suggestOpen ? "open" : ""}>
    <summary>${rows.length} ${noun} the insiders you follow trade, not on your list</summary>
    <p class="find-msg">From each followed insider's (🔔) latest SEDI and SEC search. Adding one puts
      it on your list; <b>↻ Fetch all</b> then pulls its full history.</p>
    <div class="txn-table-wrap"><table class="txn-table">
      <thead><tr><th></th><th>Company</th><th>Ticker</th><th>Traded by</th>
        <th class="t-num">Filings</th><th>Latest</th></tr></thead>
      <tbody>${body}</tbody>
    </table></div>
    ${lostLine}
  </details>`;
}

document.addEventListener("toggle", e => {
  if (e.target.classList && e.target.classList.contains("suggest-box")){
    STATE.suggestOpen = e.target.open;
  }
}, true);

document.getElementById("feed").addEventListener("click", e => {
  const add = e.target.closest(".suggest-box .add-btn");
  if (add){ e.stopPropagation(); addFoundCompany(add); }
});

/* ---- find an insider's companies on SEDI -------------------------------- */
// The app is company-first everywhere else: an insider is only visible because a
// company they traded in was scraped. So someone trading in a company you do not
// track is invisible — there is no signal to act on. SEDI's family-name search
// is the one place that signal exists, and this is its front end.

const insiderFindOpen = () =>
  !document.getElementById("insider-find").classList.contains("hidden");

function openInsiderFind(name){
  STATE.insiderFindOpener = document.activeElement;
  document.getElementById("insider-find-title").textContent = `Companies on SEDI — ${name}`;
  document.getElementById("insider-find").classList.remove("hidden");
  document.getElementById("insider-find-close").focus();
}

function closeInsiderFind(){
  document.getElementById("insider-find").classList.add("hidden");
  const opener = STATE.insiderFindOpener;
  STATE.insiderFindOpener = null;
  if (opener && typeof opener.focus === "function") opener.focus();
}

function insiderFindBody(html){
  document.getElementById("insider-find-body").innerHTML = html;
}

// One row per company the person filed against, newest-heaviest first.
function renderInsiderFind(d){
  const cos = d.companies || [];
  if (!cos.length){
    insiderFindBody(`<div class="find-msg">No SEDI filings found for ${esc(d.name)}.
      Try a shorter family name — SEDI matches on "starts with".</div>`);
    return;
  }
  const rows = cos.map(c => {
    const key = c.resolved ? `${esc(c.exchange)}:${esc(c.ticker)}` : "—";
    let action;
    if (c.on_watchlist){
      action = `<span class="muted-cell">on watchlist</span>`;
    } else if (c.resolved){
      action = `<button class="add-btn" data-add-exch="${esc(c.exchange)}"
        data-add-ticker="${esc(c.ticker)}" data-add-name="${esc(c.issuer_name)}">+ Add</button>`;
    } else {
      // The resolver could not map the legal name to a ticker — usually the
      // obscure venture names this whole feature exists to surface, so say so
      // rather than silently dropping the row.
      action = `<span class="muted-cell" title="No ticker match; add it by hand">no ticker</span>`;
    }
    return `<tr>
      <td>${esc(c.issuer_name)}</td>
      <td>${key}</td>
      <td class="t-num">${c.txn_count}</td>
      <td>${esc(c.latest_date || "—")}</td>
      <td>${action}</td>
    </tr>`;
  }).join("");
  const missing = cos.filter(c => !c.on_watchlist && c.resolved).length;
  const lead = missing
    ? `<b>${missing}</b> of these ${cos.length} are not on your watchlist yet.`
    : `All ${cos.length} are already on your watchlist.`;
  insiderFindBody(`
    <p class="find-msg">${lead} Adding one only puts it on the list — click
      <b>↻ Fetch all</b> afterwards to pull its history.</p>
    <div class="txn-table-wrap"><table class="txn-table">
      <thead><tr><th>Company</th><th>Ticker</th><th class="t-num">Filings</th>
        <th>Latest</th><th></th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`);
}

async function startInsiderFind(name){
  openInsiderFind(name);
  insiderFindBody(`<div class="find-msg">Opening SEDI for ${esc(name)}…
    A browser runs minimized; it pops up if a CAPTCHA needs solving.
    This takes a couple of minutes.</div>`);
  STATE.pendingInsider = name;
  try {
    const r = await fetch("/api/insider-search", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({name}),
    });
    const d = await r.json();
    if (r.status === 409){
      STATE.pendingInsider = null;
      insiderFindBody(`<div class="find-msg">Another SEDI job is already running. Wait for it to
        finish, then try again — they share one browser.</div>`);
      return;
    }
    if (!d.started){
      STATE.pendingInsider = null;
      insiderFindBody(`<div class="find-msg">Could not start: ${esc(d.msg || "unknown error")}</div>`);
      return;
    }
    setRefreshing(true, `Searching SEDI for ${name}…`);
    setProgress(true, 0, 0);
    if (!pollTimer) pollTimer = setInterval(pollRefresh, 1500);
  } catch(e){
    STATE.pendingInsider = null;
    insiderFindBody(`<div class="find-msg">Could not start: ${esc(e.message)}</div>`);
  }
}

async function showInsiderFindResult(){
  try {
    const d = await (await fetch("/api/insider-search")).json();
    renderInsiderFind(d);
  } catch(e){
    insiderFindBody(`<div class="find-msg">Could not read the result: ${esc(e.message)}</div>`);
  }
}

const US_BOARDS = new Set(["NYSE", "NASDAQ", "NYSEAMERICAN", "AMEX", "NYSEARCA", "ARCA",
  "BATS", "CBOE", "OTC"]);

async function addFoundCompany(btn){
  const exchange = btn.dataset.addExch, ticker = btn.dataset.addTicker;
  btn.disabled = true;
  try {
    const r = await fetch("/api/watchlist", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({
        legal_name: btn.dataset.addName, exchange, ticker,
        // SEDI finds are Canadian; EDGAR finds sit on a US board.
        country: US_BOARDS.has(String(exchange).toUpperCase()) ? "US" : "CA",
      }),
    });
    const d = await r.json();
    toast(d.msg || (d.added ? "Added." : "Not added."));
    if (d.added){
      btn.outerHTML = `<span class="muted-cell">on watchlist</span>`;
      await load();          // the Companies tab gains an (empty) card right away
    } else {
      btn.disabled = false;
    }
  } catch(e){
    btn.disabled = false;
    toast("Add failed: " + e.message);
  }
}

VIEWS.insiders = {
  what: "data",
  controls: "Filter by insider name, company, or ticker…",
  async load(){
    const d = await getJson("/api/insiders?" + rangeQuery());
    indexInsiders(d); STATE.insiders = d;
    await loadSuggestions();
  },
  render: renderInsiders,
};
