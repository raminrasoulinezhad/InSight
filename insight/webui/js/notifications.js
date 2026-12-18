// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

function notifDays(runs){
  const days = [];
  for (const run of runs || []){
    const day = new Date(run.start).toLocaleDateString(undefined,
      {weekday:"short", year:"numeric", month:"short", day:"numeric"});
    if (!days.length || days[days.length - 1].day !== day) days.push({day, runs: []});
    days[days.length - 1].runs.push(run);
  }
  return days;
}

// shares x price should be the total; a gap over 1% means one of them is off.
function totalMismatch(t){
  if (!t.shares || !t.avg_price || !t.total_value) return false;
  return Math.abs(t.shares * t.avg_price - t.total_value) > 0.01 * Math.abs(t.total_value);
}

// Names in the log open the company or insider, like everywhere else in the app.
const coLink = (exch, ticker, name) => !ticker ? esc(name || "") :
  `<button class="xnav" data-exch="${esc(exch)}" data-ticker="${esc(ticker)}" data-name="${esc(name || ticker)}"
     title="Open ${esc(name || ticker)}">${esc(name || ticker)}</button>
   <span class="ticker">${esc(exch)}:${esc(ticker)}</span>`;
const personLink = name => !name ? "" :
  `<button class="xnav" data-person="${esc(name)}" title="See every company ${esc(name)} traded">${nameHtml(name)}</button>`;

// The alert's heading: its company or insider, from the alarm it fired for.
function notifHead(e){
  const label = e.label || e.title || "";
  const [kind, ...rest] = String(e.alarm_key || "").split(":");
  if (kind === "company" && rest.length === 2) return coLink(rest[0], rest[1], label);
  if (kind === "person") return personLink(((e.trades || [])[0] || {}).insider_name || label);
  return esc(label);
}

function notifTrades(trades){
  if (!trades || !trades.length) return "";
  const num = v => v == null ? "–" : Number(v).toLocaleString(undefined, {maximumFractionDigits: 4});
  const rows = trades.map(t => {
    const bad = t.suspect || totalMismatch(t);
    const why = [t.suspect && "price far from usual", totalMismatch(t) && "total ≠ shares × price"]
      .filter(Boolean).join(", ");
    const cur = t.currency ? " " + esc(t.currency) : "";
    const money = v => v == null ? "–" : num(v) + cur;
    // A flag gets a line of its own under the trade; a clean trade needs no "ok".
    return `<tr class="${bad ? "suspect" : ""}">
      <td>${esc(t.transaction_date)}</td><td>${coLink(t.exchange, t.ticker, t.issuer_name)}</td>
      <td>${personLink(t.insider_name)}</td>
      <td>${esc(t.transaction_type)}</td><td>${num(t.shares)}</td>
      <td>${money(t.avg_price)}</td><td>${money(t.total_value)}</td>
      <td>${money(t.usual_price)}</td><td>${esc(t.source || "")}</td></tr>` +
      (bad ? `<tr class="suspect"><td colspan="9">⚠ ${esc(why)}</td></tr>` : "");
  }).join("");
  return `<table><thead><tr><th>Date</th><th>Company</th><th>Insider</th><th>Type</th><th>Shares</th>
    <th>Price each</th><th>Total</th><th>Usual price</th><th>Source</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function renderNotifications(){
  const runs = STATE.notifRuns || [];
  const count = runs.reduce((n, r) => n + r.entries.length, 0);
  const flagged = runs.reduce((n, r) => n + r.entries.reduce((m, e) =>
    m + (e.trades || []).filter(t => t.suspect || totalMismatch(t)).length, 0), 0);
  setStats(runs.length, "fetches", count, "notifications", flagged, "prices to check");
  document.getElementById("datameta").textContent = "what the last 10 fetches sent";
  document.getElementById("foot").textContent =
    "Every notification is kept on this computer. The usual price is the median of the company's buys and sells over the last year; a price over 5 times off it is flagged.";
  const time = iso => new Date(iso).toLocaleTimeString(undefined, {hour:"2-digit", minute:"2-digit"});
  const body = notifDays(runs).map(d => `<h3 class="notif-day">${esc(d.day)}</h3>` +
    d.runs.map(run => `<p class="notif-run">Fetch at ${esc(time(run.start))} ·
        ${run.entries.length} notification${run.entries.length === 1 ? "" : "s"}</p>` +
      run.entries.map(e => {
        const sent = (e.channels || []).map(c => c.channel + (c.ok ? " ✓" : " ✗")).join(", ");
        return `<div class="notif"><b>${notifHead(e)}</b>
          <span class="hint">#${esc(e.index)} · ${esc(sent || "not sent")}</span>
          <ul>${(e.lines || []).map(l => `<li>${esc(l)}</li>`).join("")}</ul>
          ${notifTrades(e.trades)}</div>`;
      }).join("")).join("")).join("");
  document.getElementById("feed").innerHTML =
    body || `<div class="nodata">No notifications yet. They appear here after a fetch finds a new trade for an alarm.</div>`;
}

VIEWS.notifications = {
  what: "notifications",
  async load(){ STATE.notifRuns = (await getJson("/api/notifications")).runs || []; },
  render: renderNotifications,
};
