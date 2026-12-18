// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/* ---- refresh (re-scrape) with status polling ---- */
const refreshBtn = document.getElementById("refresh");
const refreshMsg = document.getElementById("refreshmsg");
const progressBar = document.getElementById("progress");
const progressFill = document.getElementById("progress-fill");
let pollTimer = null;
let hideTimer = null;

// A scrape reports done/total once it knows how many companies it will fetch.
// Until then total is 0 — running, but not yet countable.
function progressPercent(done, total){
  if (!total || total < 0) return null;              // nothing countable yet
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
}

// One line for a Fetch all stage. `attention` is the SEDI bot-check notice,
// which has to win over the company count or the page still looks routine.
function phaseStatusText(p, attention){
  if (!p) return "";
  if (attention && p.detail) return p.detail;
  if (p.state === "waiting") return "waiting";
  if (p.state === "skipped") return p.detail || "skipped";
  if (p.state === "failed") return p.detail || "failed";
  if (p.state === "done") return p.detail || "done";
  if (p.total){
    const n = Math.min(p.done + 1, p.total);
    return p.label ? (n + " of " + p.total + " " + p.label) : (n + " of " + p.total);
  }
  return p.detail || "starting";
}

function renderPhases(phases, attention){
  const box = document.getElementById("phases");
  if (!box) return false;
  if (!phases || !phases.length){
    box.classList.add("hidden");
    box.innerHTML = "";
    return false;
  }
  box.classList.remove("hidden");
  box.innerHTML = phases.map(p => {
    const ask = !!(attention && p.name === "SEDI");
    const running = p.state === "running";
    const known = running && p.total > 0;
    const pct = known
      ? progressPercent(Math.min(p.done + 1, p.total), p.total)
      : (p.state === "done" ? 100 : null);
    const barClass = "progress phase-bar" + (running && !p.total ? " indeterminate" : "");
    const width = pct === null ? "" : (pct + "%");
    return `<div class="phase ${esc(p.state)}${ask ? " attention" : ""}">
      <div class="phase-top"><span class="pname">${esc(p.name)}</span>` +
      `<span class="pstat">${esc(phaseStatusText(p, ask))}</span></div>
      <div class="${barClass}"><div class="progress-fill" style="width:${width}"></div></div>
    </div>`;
  }).join("");
  return true;
}

function setProgress(on, done, total){
  progressBar.classList.toggle("hidden", !on);
  if (!on){
    progressBar.classList.remove("indeterminate");
    progressFill.style.width = "0%";
    progressBar.removeAttribute("aria-valuenow");
    return;
  }
  const pct = progressPercent(done, total);
  // Unknown count: an animated stripe. A determinate bar frozen at 0% for the
  // minute it takes to open a browser is indistinguishable from a hang.
  progressBar.classList.toggle("indeterminate", pct === null);
  if (pct === null){
    progressFill.style.width = "";
    progressBar.removeAttribute("aria-valuenow");
  } else {
    progressFill.style.width = pct + "%";
    progressBar.setAttribute("aria-valuenow", String(pct));
  }
}

function setRefreshing(on, msg){
  refreshBtn.disabled = on;                    // one job slot for every fetch
  refreshBtn.textContent = on ? "↻ Fetching…" : "↻ Fetch all";
  refreshMsg.textContent = msg || "";
}

async function pollRefresh(){
  try {
    const d = await (await fetch("/api/refresh/status", {poll:true})).json();
    const attention = !!(d.running && d.attention);
    const phased = renderPhases(d.phases, attention);
    // The four rows are the status. The single line is the bot-check notice,
    // or the summary once the job has finished.
    refreshMsg.textContent = (phased && d.running && !attention) ? "" : (d.message || "");
    refreshMsg.classList.toggle("attention", attention);
    if (d.running){
      if (phased) setProgress(false);
      else setProgress(true, d.done, d.total);
      return;   // keep polling
    }
    clearInterval(pollTimer); pollTimer = null;
    setRefreshing(false, d.message);
    const insider = STATE.pendingInsider;
    STATE.pendingInsider = null;
    if (d.ok){
      // Land on full and hold a beat, so the bar is seen finishing rather than
      // vanishing at whatever the last poll happened to catch (e.g. 11 of 12).
      setProgress(true, 1, 1);
      hideTimer = setTimeout(()=>{ setProgress(false); renderPhases([]); }, 900);
      if (insider) await showInsiderFindResult();
      else await load();                       // show freshly scraped data
    } else {
      setProgress(false);                      // failed: don't imply completion
      renderPhases([]);
      if (insider){
        insiderFindBody(`<div class="find-msg">${esc(d.message || "The search failed.")}</div>`);
      }
    }
    // The stage bars close once the job is over. A clean run's summary fades too;
    // one where something failed stays until the next job, since it names what
    // stopped ("SEDI stopped: …") and the bars no longer show it.
    if (d.ok && !d.warn) setTimeout(()=>{ refreshMsg.textContent = ""; }, 6000);
  } catch(e){
    clearInterval(pollTimer); pollTimer = null;
    setProgress(false);
    setRefreshing(false, "status check failed: " + e.message);
  }
}

async function startRefresh(url, startMsg){
  clearTimeout(hideTimer);                     // a run starting inside the
  hideTimer = null;                            // hold-at-100% window keeps its bar
  setRefreshing(true, startMsg);
  renderPhases([]);
  setProgress(true, 0, 0);                     // indeterminate until the count lands
  try {
    const r = await fetch(url, { method:"POST" });
    if (r.status === 409){ setRefreshing(true, "A refresh is already running…"); }
    if (!pollTimer) pollTimer = setInterval(pollRefresh, 1500);
  } catch(e){
    setProgress(false);
    setRefreshing(false, "Could not start: " + e.message);
  }
}

refreshBtn.addEventListener("click", () => {
  if (refreshBtn.disabled) return;
  startRefresh("/api/refresh?source=all", "Starting…");
});
