// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Precompute a lowercased search string per company/box/person once when data
// loads, so filtering on each keystroke is a plain substring test (no per-item
// array-build/join/lowercase). This is the app's main hot path.
function indexCompanies(d){
  STATE.sediPages = new Set(d.sedi_pages || []);
  for (const c of d.companies || []){
    c._hay = (c.issuer_name + " " + c.exchange + ":" + c.ticker).toLowerCase();
    for (const t of c.transactions || [])
      t._hay = ((t.insider_name||"") + " " + nickOf(t.insider_name) + " " + (t.insider_role||"")).toLowerCase();
  }
}
function indexInsiders(d){
  for (const p of d.insiders || []){
    const cos = (p.companies||[]).map(c => c.issuer_name+" "+c.ticker+" "+c.exchange).join(" ");
    p._hay = ((p.insider_name||"") + " " + nickOf(p.insider_name) + " " + (p.roles||[]).join(" ") + " " + cos).toLowerCase();
  }
}

function boxMatchesFilter(box){
  const f = STATE.filter;
  if (f === "all") return true;
  if (f === "inst") return box.entity_type === "institution" || box.is_issuer_buyback;
  if (f === "buy") return box.net_value > 0;
  if (f === "sell") return box.net_value < 0;
  return true;
}

// The segmented control filters the individual transaction rows shown for a
// company: buy/sell keep only that side, "inst" keeps institution/buyback rows.
function txnMatchesFilter(t){
  const f = STATE.filter;
  if (f === "all") return true;
  if (f === "inst") return t.entity_type === "institution" || t.is_issuer_buyback;
  if (f === "buy")  return t.side === "buy";
  if (f === "sell") return t.side === "sell";
  return true;
}

// Graph 1 — every buy/sell as a dot sitting ON a single date axis: a compact
// "note bar" rather than a lollipop chart. Position = when, colour = side,
// radius = share count (so magnitude survives losing the stems). Kept to one
// thin strip so a company card stays scannable at a glance.
function svgTimeline(txns){
  // No axis labels at all — the strip is a shape to glance at, and the table
  // below carries every exact date and share count. So the dots get the full
  // width, inset only enough that the widest one can't clip.
  const W = 600, H = 20, mid = H / 2, rMin = 1.6, rMax = 6, padX = rMax + 1;
  const times = txns.map(t => Date.parse(t.date));
  let minT = Math.min(...times), maxT = Math.max(...times);
  if (minT === maxT){ minT -= 864e5; maxT += 864e5; }   // single date → pad ±1d
  const maxSh = Math.max(...txns.map(t => t.shares||0)) || 1;
  // sqrt so a dot's *area* tracks share count — linear radius over-weights the
  // big trades and makes everything else vanish.
  // Collapse marks that would land on the same pixel and side, keeping the
  // largest. They were painting on top of each other anyway, so the strip looks
  // identical — but a company with thousands of trades in a wide window now
  // costs one node per visible position instead of one per transaction.
  const byPixel = new Map();
  for (const t of txns){
    const x = padX + (Date.parse(t.date)-minT)/(maxT-minT)*(W-padX*2);
    const r = rMin + Math.sqrt((t.shares||0)/maxSh) * (rMax - rMin);
    const cls = t.side === "buy" ? "buy" : "sell";
    const key = Math.round(x) + cls;
    const prev = byPixel.get(key);
    if (!prev || r > prev.r) byPixel.set(key, {x, r, cls});
  }
  const marks = [...byPixel.values()].map(m =>
    `<circle class="tl-${m.cls}" cx="${m.x.toFixed(1)}" cy="${mid}" r="${m.r.toFixed(1)}"/>`
  ).join("");
  return `<svg viewBox="0 0 ${W} ${H}" class="svg-chart">
    <line class="axis" x1="0" y1="${mid}" x2="${W}" y2="${mid}"/>
    ${marks}
  </svg>`;
}

function renderCharts(rows){
  const bs = rows.filter(t => (t.side==="buy" || t.side==="sell") && t.date && (t.shares||0) > 0);
  if (!bs.length) return `<div class="empty">No dated buy/sell share activity to chart.</div>`;
  return `<div class="charts">
    <div class="chart">
      <div class="chart-h">Transactions over time — buys (green), sells (red) · dot size = shares</div>
      ${svgTimeline(bs)}
    </div>
  </div>`;
}

// How many transactions a company shows before you ask for the rest.
//
// The feed is rebuilt as one innerHTML assignment, so its cost is the total row
// count: a 2-year window over 96 companies meant 21,416 rows, ~195k DOM nodes
// and a ~700 ms freeze on every filter keystroke. Nobody reads 400 rows of one
// company at once, so the tail is pure cost — it stays one click away instead.
const ROWS_PER_COMPANY = 25;

function renderTxnTable(rows, key){
  const total = rows.length;
  const capped = key != null && !STATE.expanded.has(key) && total > ROWS_PER_COMPANY;
  const shown = capped ? rows.slice(0, ROWS_PER_COMPANY) : rows;
  const more = capped
    ? `<tfoot><tr><td colspan="7" class="t-more">
         Showing the ${ROWS_PER_COMPANY} most recent of ${total.toLocaleString()} —
         <button class="show-all" data-key="${esc(key)}">show all</button>
       </td></tr></tfoot>`
    : (key != null && total > ROWS_PER_COMPANY
        ? `<tfoot><tr><td colspan="7" class="t-more">
             Showing all ${total.toLocaleString()} —
             <button class="show-all" data-key="${esc(key)}">show fewer</button>
           </td></tr></tfoot>`
        : "");
  const body = shown.map(t => {
    const cur = t.currency || "";
    const sideCls = t.side === "buy" ? "t-buy" : t.side === "sell" ? "t-sell" : "";
    const kind = t.is_issuer_buyback ? "buyback"
      : (t.entity_type === "institution" ? "institution" : "");
    const badge = kind ? `<span class="t-badge ${kind}">${kind}</span>` : "";
    // A buyback's "insider" is the issuer itself, and the Insiders tab excludes
    // those by design — so it stays plain text rather than a link to nowhere.
    const who = t.is_issuer_buyback
      ? esc(t.insider_name)
      : `<button class="xnav" data-person="${esc(t.insider_name)}"
           title="See every company ${esc(t.insider_name)} traded">${nameHtml(t.insider_name)}</button>`;
    return `<tr>
      <td class="t-date">${esc(t.date||"—")}</td>
      <td>${who}${badge}</td>
      <td class="t-role">${esc(t.insider_role||"—")}</td>
      <td class="${sideCls}">${esc(t.type||t.side)}</td>
      <td class="t-num">${fmtShares(t.shares)}</td>
      <td class="t-num">${fmtPrice(t.avg_price, cur)}</td>
      <td class="t-num ${sideCls}">${fmtMoney(t.total_value, cur)}</td>
    </tr>`;
  }).join("");
  return `<div class="txn-table-wrap"><table class="txn-table">
    <thead><tr>
      <th>Date</th><th>Insider</th><th>Role</th><th>Type</th>
      <th class="t-num">Shares</th><th class="t-num">Price</th><th class="t-num">Value</th>
    </tr></thead>
    <tbody>${body}</tbody>
    ${more}
  </table></div>`;
}

function renderCompany(c){
  const q = STATE.qnorm;
  const coMatch = !q || c._hay.includes(q);
  const all = c.transactions || [];
  const rows = all.filter(t => txnMatchesFilter(t) && (coMatch || t._hay.includes(q)));
  // if a query is set and neither the company nor any transaction matches, skip
  if (q && !coMatch && rows.length === 0) return "";
  const warn = c.confirmed === false
    ? `<span class="pill-warn">unverified ticker</span>` : "";
  let body;
  if (all.length === 0){
    body = `<div class="empty">No insider transactions found yet (source may not cover this issuer — see README).</div>`;
  } else if (rows.length === 0){
    body = `<div class="empty">No transactions match the current filter.</div>`;
  } else {
    // The chart keeps every transaction — it is the summary of the window, and
    // a dot is one node. Only the table, which is ~10 nodes a row, is capped.
    body = renderCharts(rows) + renderTxnTable(rows, `${c.exchange}:${c.ticker}`);
  }
  const nIns = c.insider_count === 1 ? "1 insider" : `${c.insider_count} insiders`;
  const hasSedi = STATE.sediPages.has(`${c.exchange}:${c.ticker}`);
  const sediBtn = hasSedi
    ? `<a class="sedi-link" target="_blank" rel="noopener"
         href="/api/sedi-page?exchange=${encodeURIComponent(c.exchange)}&ticker=${encodeURIComponent(c.ticker)}"
         title="Open this company's official SEDI report (saved during the last SEDI fetch)">⛏ SEDI report</a>`
    : "";
  return `
  <section class="company">
    <div class="company-head">
      <span class="name">${esc(c.issuer_name)}</span>
      <span class="ticker">${esc(c.exchange)}:${esc(c.ticker)}</span>
      <span class="sub">${nIns} · ${c.txn_count} txns${c.latest_date? " · latest "+esc(c.latest_date) : ""}</span>
      ${warn}
      ${sediBtn}
      <button type="button" class="sedi-link chart-btn" title="Open the price chart for this company"
        data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}">Chart</button>
      ${noteBtn(c)}
      ${bellBtn("company", {exch:c.exchange, ticker:c.ticker, label:c.issuer_name})}
      <button class="del-co" title="Remove from watchlist"
        data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}" data-name="${esc(c.issuer_name)}">✕ Remove</button>
    </div>
    ${renderNote(c)}
    ${body}
  </section>`;
}

function setStats(a, la, b, lb, c, lc){
  document.getElementById("s-cov").textContent = a; document.getElementById("l-cov").textContent = la;
  document.getElementById("s-txn").textContent = b; document.getElementById("l-txn").textContent = lb;
  document.getElementById("s-co").textContent = c;  document.getElementById("l-co").textContent = lc;
}

function setMeta(d){
  document.getElementById("datameta").textContent =
    d.data_date ? `data as of ${d.data_date}` : "no data file yet — run a refresh";
  const hist = d.history_files > 1
    ? ` · merged ${d.history_files} daily snapshots (history accumulates as you refresh)` : "";
  document.getElementById("foot").textContent =
    `Source: ${d.data_file||"none"}${hist} · normalized insider transactions · reload after re-scraping to refresh.`;
}

function render(){
  if (STATE.view === "interviews") return renderInterviews();
  if (STATE.view === "alarms") return renderAlarms();
  if (STATE.view === "notifications") return renderNotifications();
  if (STATE.view === "insiders") return renderInsiders();
  if (STATE.view === "chart") return renderChart();
  if (STATE.view === "graph") return renderGraph();
  if (STATE.view === "stakes") return renderStakes();
  return renderCompanies();
}

/* ---- Graph tab -----------------------------------------------------------
   The insiders with a bell, and the companies at least two of them have traded
   in the last two years. One active insider can touch hundreds of names, so a
   company with a single follower is left off: the picture is the overlap, and
   a bigger count is the more interesting company. */

// Names with no alarm. The buyer/seller filter hides cards, which would hide
// names from a review of who is not notified, so this list ignores it. The
// search box still applies.
function unalarmedCompanies(companies, alarmKeys, q){
  const out = [];
  for (const c of companies || []){
    if (alarmKeys.has(companyKey(c.exchange, c.ticker))) continue;
    const hay = c._hay || (c.issuer_name + " " + c.exchange + ":" + c.ticker).toLowerCase();
    if (q && !hay.includes(q)) continue;
    out.push(c);
  }
  out.sort((a, b) => (a.issuer_name || "").localeCompare(b.issuer_name || ""));
  return out;
}
function unalarmedInsiders(insiders, alarmKeys, q){
  const out = [];
  for (const p of insiders || []){
    if (alarmKeys.has(personKey(p.insider_name))) continue;
    const hay = p._hay || (p.insider_name || "").toLowerCase();
    if (q && !hay.includes(q)) continue;
    out.push(p);
  }
  out.sort((a, b) => (a.insider_name || "").localeCompare(b.insider_name || ""));
  return out;
}
function quietListHtml(kind, rows){
  const one = rows.length === 1;
  const noun = kind === "person"
    ? (one ? "insider is" : "insiders are")
    : (one ? "company is" : "companies are");
  const head = rows.length
    ? `${rows.length} ${noun} not set to notify you. The bell turns notification on.`
    : "Everyone on this page is set to notify you.";
  const body = rows.map(row => {
    if (kind === "person"){
      return `<div class="quiet-row"><span class="lbl">${nameHtml(row.insider_name)}</span>
        ${bellBtn("person", {name:row.insider_name, label:row.insider_name})}</div>`;
    }
    return `<div class="quiet-row"><span class="lbl">${esc(row.issuer_name)}</span>
      <span class="ticker">${esc(row.exchange)}:${esc(row.ticker)}</span>
      ${bellBtn("company", {exch:row.exchange, ticker:row.ticker, label:row.issuer_name})}</div>`;
  }).join("");
  return `<p class="quiet-head">${head}</p><div class="quiet-list">${body}</div>`;
}
function syncUnalarmedBtn(){
  const b = document.getElementById("unalarmed");
  if (!b) return;
  b.classList.toggle("on", !!STATE.unalarmed);
  b.setAttribute("aria-pressed", STATE.unalarmed ? "true" : "false");
}

function renderCompanies(){
  const d = STATE.data;
  if (!d){ return; }
  setStats(d.covered_companies, "companies with activity",
           d.total_transactions, "transactions",
           d.total_companies, "on watchlist");
  setMeta(d);
  syncUnalarmedBtn();
  if (STATE.unalarmed){
    const rows = unalarmedCompanies(d.companies, STATE.alarmKeys, STATE.qnorm);
    const html = quietListHtml("company", rows);
    document.getElementById("feed").innerHTML = rows.length
      ? html : `<p class="quiet-head">${STATE.qnorm
        ? "No companies match your filter."
        : "Everyone on this page is set to notify you."}</p>`;
    return;
  }
  const html = d.companies.map(renderCompany).join("");
  document.getElementById("feed").innerHTML =
    html.trim() ? html : `<div class="nodata">Nothing matches your filter.</div>`;
}

/* ---- add-company-by-name flow with disambiguation picker ---- */
const flag = cc => ({CA:"🇨🇦",US:"🇺🇸",GB:"🇬🇧",DE:"🇩🇪",HK:"🇭🇰",AU:"🇦🇺"}[cc]||cc||"");
const picker = document.getElementById("picker");
const addq = document.getElementById("addq");
const addToggle = document.getElementById("addtoggle");
const addRow = document.getElementById("addrow");
let searchTimer = null, lastQuery = "";

function hidePicker(){ picker.classList.add("hidden"); picker.innerHTML = ""; }
function showPicker(html){ picker.innerHTML = html; picker.classList.remove("hidden"); }

// The add-company search box is revealed on demand (via the "＋ Add company"
// button) so it doesn't sit next to the filter box; it collapses again once a
// company is picked, the user clicks away, or Escape is pressed.
function showAdder(){
  addRow.classList.remove("hidden");
  addToggle.style.display = "none";
  addq.focus();
}
function hideAdder(){
  hidePicker();
  addRow.classList.add("hidden");
  addToggle.style.display = "";
  addq.value = ""; lastQuery = "";
}

async function runSearch(){
  const q = addq.value.trim();
  lastQuery = q;
  if (q.length < 2){ hidePicker(); return; }
  showPicker(`<div class="msg">Searching “${esc(q)}”…</div>`);
  try {
    const r = await fetch("/api/search?q=" + encodeURIComponent(q));
    const d = await r.json();
    if (q !== lastQuery) return;           // a newer query superseded this one
    const cands = d.candidates || [];
    if (!cands.length){ showPicker(`<div class="msg">No matching issuers found.</div>`); return; }
    showPicker(cands.map((c,i) => `
      <div class="cand" data-i="${i}">
        <span class="flag">${esc(flag(c.country))}</span>
        <div class="nm">
          <div>${esc(c.legal_name)}</div>
          <div class="sub">${esc(c.exchange_raw||c.exchange)} · ${esc(c.country)}</div>
        </div>
        <span class="tk">${esc(c.exchange)}:${esc(c.ticker)}</span>
      </div>`).join(""));
    picker._cands = cands;
  } catch(e){
    showPicker(`<div class="msg">Search failed: ${esc(e.message)}</div>`);
  }
}

async function addCandidate(c){
  hideAdder();
  try {
    const r = await fetch("/api/watchlist", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(c),
    });
    const d = await r.json();
    toast(d.msg || (d.added ? "Added." : "Not added."));
    if (d.added) await load();
  } catch(e){ toast("Add failed: " + e.message); }
}

async function removeCompany(exchange, ticker, name){
  const label = `${name} (${exchange}:${ticker})`;
  if (!confirm(`Remove ${label} from the watchlist?`)) return;
  try {
    const r = await fetch(
      "/api/watchlist?exchange=" + encodeURIComponent(exchange) + "&ticker=" + encodeURIComponent(ticker),
      { method:"DELETE" });
    const d = await r.json();
    toast(d.msg || (d.removed ? "Removed." : "Not removed."));
    if (d.removed) await load();
  } catch(e){ toast("Remove failed: " + e.message); }
}
