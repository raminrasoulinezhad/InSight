// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/* ---- Alarms tab: notification settings + alarm list ---- */
async function loadAlarms(){
  try {
    STATE.notify = await (await fetch("/api/notify/config")).json();
  } catch(e){ STATE.notify = STATE.notify || {email:{},ntfy:{},alarms:[]}; }
  STATE.alarmKeys = new Set();
  STATE.alarmById = {};
  for (const a of (STATE.notify.alarms||[])){
    const k = a.type === "person" ? personKey(a.name) : companyKey(a.exchange, a.ticker);
    STATE.alarmKeys.add(k); STATE.alarmById[k] = a.id;
  }
}

async function toggleAlarm(ds){
  const key = ds.atype === "person" ? personKey(ds.name) : companyKey(ds.exch, ds.ticker);
  try {
    if (STATE.alarmKeys.has(key)){
      const id = STATE.alarmById[key];
      const d = await (await fetch("/api/alarms?id=" + encodeURIComponent(id), {method:"DELETE"})).json();
      toast(d.msg || "Alarm removed.");
    } else {
      const body = ds.atype === "person"
        ? {type:"person", name:ds.name, label:ds.label}
        : {type:"company", exchange:ds.exch, ticker:ds.ticker, label:ds.label};
      const d = await (await fetch("/api/alarms", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)})).json();
      toast(d.msg || (d.added ? "Alarm set." : "Not set."));
    }
    await loadAlarms(); render();
  } catch(e){ toast("Alarm failed: " + e.message); }
}

function alarmRow(a){
  return `
    <div class="alarm-row">
      <span class="lbl">${a.type === "person" && nickOf(a.name) ? nameHtml(a.name) : esc(a.label)}</span>
      <button class="del-co del-alarm" data-id="${esc(a.id)}" title="Delete alarm">✕ Delete</button>
    </div>`;
}

// Companies and insiders are different things to watch — one is "any trade in
// this stock", the other "any trade by this person, anywhere" — so the list
// keeps them apart instead of interleaving two kinds of row.
function alarmSection(title, rows, empty){
  return `
    <div class="panel">
      <h3>${title} (${rows.length})</h3>
      ${rows.length ? rows.map(alarmRow).join("") : `<div class="hint">${empty}</div>`}
    </div>`;
}

// The Alarms tab is the list of what you're watching. Setting up *how* you get
// told (email / push) lives in Settings ▸ Notifications, since that is
// configured once and then left alone.
/* ---- Interviews ----------------------------------------------------------
   Same shape as the Companies tab: one card per thing, with what was found
   inside it. A company already on the watchlist can take its bullets straight
   into its notes; one that is not is a *suggestion*, and lives in its own box
   so it never reads as something already added. */

function renderAlarms(){
  const n = STATE.notify || {email:{},ntfy:{},alarms:[]};
  const e = n.email || {}, y = n.ntfy || {};
  const alarms = n.alarms || [];
  const companies = alarms.filter(a => a.type === "company");
  const people = alarms.filter(a => a.type === "person");
  setStats(alarms.length, "alarms",
           e.enabled ? "on" : "off", "email",
           y.enabled ? "on" : "off", "push");
  document.getElementById("datameta").textContent = "alarms you have set";
  document.getElementById("foot").textContent =
    "Alarms fire after each scrape (daily timer or Refresh) when a watched company/person has a new transaction.";

  const channels = [e.enabled && "email", y.enabled && "push"].filter(Boolean);
  const banner = alarms.length && !channels.length
    ? `<div class="panel"><h3>⚠ No delivery channel is on</h3>
         <p class="hint">These alarms will not reach you until you enable email or push
         in <b>Settings ⚙ ▸ Notifications</b>.</p></div>`
    : "";

  document.getElementById("feed").innerHTML = banner
    + alarmSection("🏢 Companies", companies,
        "No company alarms. Use the 🔔 button on a company to add one.")
    + alarmSection("👤 Insiders", people,
        "No insider alarms. Use the 🔔 button on an insider to add one.")
    + `<p class="settings-hint">Delivery (email / push) is set up in
         <b>Settings ⚙ ▸ Notifications</b>.</p>`;

  document.querySelectorAll(".del-alarm").forEach(b => b.addEventListener("click", async () => {
    const d = await (await fetch("/api/alarms?id=" + encodeURIComponent(b.dataset.id), {method:"DELETE"})).json();
    toast(d.msg || "Removed."); await loadAlarms(); render();
  }));
}

/* ---- Notifications tab ---------------------------------------------------
   What the last ten fetches sent, by day. Alerts sent since prices were checked
   carry each trade's numbers, so a price that looks wrong can be traced. */

VIEWS.alarms = { what: "alarms", load: loadAlarms, render: renderAlarms };
