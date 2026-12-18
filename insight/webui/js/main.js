// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

async function load(){
  if (STATE.view === "interviews"){ await loadInterviews(); render(); return; }
  if (STATE.view === "alarms"){ await loadAlarms(); render(); return; }
  if (STATE.view === "notifications"){
    try {
      STATE.notifRuns = (await (await fetch("/api/notifications")).json()).runs || [];
      render();
    } catch(e){
      document.getElementById("feed").innerHTML =
        `<div class="nodata">Failed to load notifications: ${esc(e.message)}</div>`;
    }
    return;
  }
  if (STATE.view === "graph"){
    try {
      const [r, s] = await Promise.all([
        fetch("/api/insiders?months=" + GRAPH_MONTHS),
        fetch("/api/stakes"),
      ]);
      STATE.graph = await r.json();
      STATE.stakes = await s.json();
      render();
    } catch(e){
      document.getElementById("feed").innerHTML =
        `<div class="nodata">Failed to load the graph: ${esc(e.message)}</div>`;
    }
    return;
  }
  if (STATE.view === "stakes"){
    try {
      STATE.stakes = await (await fetch("/api/stakes")).json();
      render();
    } catch(e){
      document.getElementById("feed").innerHTML =
        `<div class="nodata">Failed to load holders: ${esc(e.message)}</div>`;
    }
    return;
  }
  if (STATE.view === "chart"){
    // The company list is the whole watchlist at any range, so a chart open
    // reuses whatever the Companies tab already loaded.
    if (!STATE.data){
      try {
        const r = await fetch("/api/data?days=14");
        const d = await r.json();
        indexCompanies(d); STATE.data = d;
      } catch(e){
        document.getElementById("feed").innerHTML =
          `<div class="nodata">Failed to load the watchlist: ${esc(e.message)}</div>`;
        return;
      }
    }
    render();
    return;
  }
  try {
    const url = STATE.view === "insiders" ? "/api/insiders" : "/api/data";
    // Range token is "dN" for a week/day window, else a plain month count.
    const qp = STATE.range[0] === "d"
      ? "days=" + STATE.range.slice(1)
      : "months=" + STATE.range;
    const r = await fetch(url + "?" + qp);
    const d = await r.json();
    if (STATE.view === "insiders"){
      indexInsiders(d); STATE.insiders = d;
      await loadSuggestions();
    }
    else { indexCompanies(d); STATE.data = d; }
    render();
    reportJump();
  } catch(e){
    document.getElementById("feed").innerHTML =
      `<div class="nodata">Failed to load data: ${esc(e.message)}</div>`;
  }
}

const feed = document.getElementById("feed");

feed.addEventListener("click", e => {
  const chartRow = e.target.closest(".chart-row");
  if (chartRow){ selectChartSymbol(chartRow.dataset.symbol); return; }
  const chartBtn = e.target.closest(".chart-btn");
  if (chartBtn){ goToChart(chartBtn.dataset.exch, chartBtn.dataset.ticker); return; }
  const bell = e.target.closest(".bell");
  if (bell){ toggleAlarm(bell.dataset); return; }
  const nick = e.target.closest("[data-nick]");
  if (nick){ editNickname(nick.dataset.nick); return; }
  const find = e.target.closest("[data-find-insider]");
  if (find){ startInsiderFind(find.dataset.findInsider); return; }
  const showAll = e.target.closest(".show-all");
  if (showAll){
    const k = showAll.dataset.key;
    if (STATE.expanded.has(k)) STATE.expanded.delete(k); else STATE.expanded.add(k);
    render();
    return;
  }
  const dropHolder = e.target.closest("[data-remove-holder]");
  if (dropHolder){ postStake({remove: dropHolder.dataset.removeHolder}); return; }
  const filer = e.target.closest("[data-filer]");
  if (filer){ postStake({name: filer.dataset.filer}); return; }
  const gnode = e.target.closest(".gnode");
  if (gnode){ openGraphNode(gnode); return; }
  const xnav = e.target.closest(".xnav");
  if (xnav){
    if (xnav.dataset.person) goToPerson(xnav.dataset.person);
    else goToCompany(xnav.dataset.exch, xnav.dataset.ticker, xnav.dataset.name);
    return;
  }
  const note = e.target.closest(".note-btn");
  if (note){
    const k = note.dataset.nk;
    if (STATE.notesOpen.has(k)){ STATE.notesOpen.delete(k); delete STATE.noteDraft[k]; }
    else STATE.notesOpen.add(k);
    render();
    // focus the editor and park the caret at the end of the last bullet
    const ta = document.querySelector(`.note-ta[data-nk="${CSS.escape(k)}"]`);
    if (ta){ ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
    return;
  }
  const sumBtn = e.target.closest(".note-sum");
  if (sumBtn){ STATE.tidyTotal = 1; openTidy(sumBtn.dataset, "summary"); return; }
  const tidyBtn = e.target.closest(".note-tidy");
  if (tidyBtn){ openTidy(tidyBtn.dataset); return; }
  const save = e.target.closest(".note-save");
  if (save){ saveNote(save.dataset); return; }
  const cancel = e.target.closest(".note-cancel");
  if (cancel){
    STATE.notesOpen.delete(cancel.dataset.nk);
    delete STATE.noteDraft[cancel.dataset.nk];
    render();
    return;
  }
  const btn = e.target.closest(".del-co");
  if (btn && btn.dataset.ticker && !btn.classList.contains("del-alarm"))
    removeCompany(btn.dataset.exch, btn.dataset.ticker, btn.dataset.name);
});

// Notes are a bullet list by default: Enter opens the next bullet, and
// backspacing into an empty bullet removes it rather than stranding a "• ".
feed.addEventListener("keydown", e => {
  const ta = e.target.closest(".note-ta");
  if (!ta) return;
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)){
    e.preventDefault();
    const btn = ta.parentElement.querySelector(".note-save");
    if (btn) saveNote(btn.dataset);
    return;
  }
  if (e.key === "Enter"){
    e.preventDefault();
    const s = ta.selectionStart, t = ta.value;
    ta.value = t.slice(0, s) + "\n" + BULLET + t.slice(ta.selectionEnd);
    ta.setSelectionRange(s + 1 + BULLET.length, s + 1 + BULLET.length);
    STATE.noteDraft[ta.dataset.nk] = ta.value;
    return;
  }
  if (e.key === "Escape"){
    STATE.notesOpen.delete(ta.dataset.nk);
    delete STATE.noteDraft[ta.dataset.nk];
    render();
    return;
  }
  if (e.key === "Backspace" && ta.selectionStart === ta.selectionEnd){
    const s = ta.selectionStart, t = ta.value;
    const lineStart = t.lastIndexOf("\n", s - 1) + 1;
    // caret sits just past a bullet marker with nothing typed after it
    if (s === lineStart + BULLET.length && t.slice(lineStart, s) === BULLET){
      e.preventDefault();
      const cut = lineStart === 0 ? 0 : lineStart - 1;   // also eat the newline
      ta.value = t.slice(0, cut) + t.slice(s);
      ta.setSelectionRange(cut, cut);
      STATE.noteDraft[ta.dataset.nk] = ta.value;
    }
  }
});

feed.addEventListener("input", e => {
  const ta = e.target.closest(".note-ta");
  if (!ta) return;
  // an emptied box still offers a bullet to type on
  if (ta.value === "") ta.value = BULLET;
  STATE.noteDraft[ta.dataset.nk] = ta.value;
});

addToggle.addEventListener("click", showAdder);
addq.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 280);
});
addq.addEventListener("keydown", e => {
  if (e.key === "Enter"){ clearTimeout(searchTimer); runSearch(); }
  if (e.key === "Escape"){ clearTimeout(searchTimer); hideAdder(); }
});
document.getElementById("addbtn").addEventListener("click", () => { clearTimeout(searchTimer); runSearch(); });
picker.addEventListener("click", e => {
  const row = e.target.closest(".cand");
  if (row && picker._cands) addCandidate(picker._cands[+row.dataset.i]);
});
document.addEventListener("click", e => {
  if (!e.target.closest(".adder")) hideAdder();
});

let qTimer = null;
document.getElementById("q").addEventListener("input", e => {
  pushNav("search");               // records the query you're leaving, not each letter
  STATE.q = e.target.value;
  STATE.qnorm = STATE.q.trim().toLowerCase();
  clearTimeout(qTimer);            // debounce so huge lists don't re-render per keystroke
  qTimer = setTimeout(render, 90);
});
document.getElementById("range").addEventListener("change", e => {
  pushNav("range");
  STATE.range = e.target.value; load();
});
document.getElementById("unalarmed").addEventListener("click", () => {
  STATE.unalarmed = !STATE.unalarmed;
  render();
});
document.querySelectorAll("#filter button").forEach(b => {
  b.addEventListener("click", () => {
    if (b.classList.contains("active")) return;
    pushNav("filter");
    document.querySelectorAll("#filter button").forEach(x => x.classList.remove("active"));
    b.classList.add("active");
    STATE.filter = b.dataset.f; render();
  });
});
// [data-view] so the Back button sharing this row isn't mistaken for a tab.
document.querySelectorAll("#tabs button[data-view]").forEach(b => {
  b.addEventListener("click", () => {
    if (b.classList.contains("active")) return;
    pushNav("tab");
    document.querySelectorAll("#tabs button[data-view]").forEach(x => x.classList.remove("active"));
    b.classList.add("active");
    STATE.view = b.dataset.view;
    applyViewChrome();
    document.getElementById("feed").innerHTML = `<div class="nodata">Loading…</div>`;
    load();
  });
});

document.getElementById("back").addEventListener("click", goBack);

/* ---- settings dialog wiring ---- */
document.getElementById("settings-open").addEventListener("click", () => openSettings());
document.getElementById("settings-close").addEventListener("click", closeSettings);
document.getElementById("settings-nav").addEventListener("click", e => {
  const b = e.target.closest("button[data-page]");
  if (!b) return;
  STATE.settingsPage = b.dataset.page;
  if (b.dataset.page === "storage"){
    loadStorage().then(() => { if (STATE.settingsPage === "storage") renderSettings(); });
  }
  if (b.dataset.page === "ai"){
    loadAi().then(() => { if (STATE.settingsPage === "ai") renderSettings(); });
  }
  renderSettings();
});
document.getElementById("settings-pane").addEventListener("click", e => {
  const card = e.target.closest(".theme-card");
  if (card) pickTheme(card.dataset.themeId);
  if (e.target.id === "storage-move") submitStorage(false);
  if (e.target.id === "summarize-all"){ closeSettings(); startSummaries(longNotes()); }
  if (e.target.id === "storage-local") submitStorage(true);
  const save = e.target.closest("[data-ai-save]");
  if (save){
    const id = save.dataset.aiSave;
    const input = document.querySelector(`.ai-key[data-ai="${id}"]`);
    const key = (input && input.value || "").trim();
    if (!key){ toast("Paste a key first."); return; }
    postAi({id, key, enabled:true});
  }
  const clear = e.target.closest("[data-ai-clear]");
  if (clear) postAi({id: clear.dataset.aiClear, key:""});
});
document.getElementById("settings-pane").addEventListener("change", e => {
  if (e.target.id === "follow-system") setFollowSystem(e.target.checked);
  if (e.target.id === "autostart-on") setAutostart(e.target.checked);
  if (e.target.classList.contains("ai-on")) postAi({id: e.target.dataset.ai, enabled: e.target.checked});
});
// Clicking the backdrop (but not the card) closes, like any modal.
document.getElementById("settings").addEventListener("click", e => {
  if (e.target.id === "settings") closeSettings();
});

document.getElementById("tidy-close").addEventListener("click", closeTidy);
document.getElementById("tidy-apply").addEventListener("click", applyTidy);
document.getElementById("tidy-skip").addEventListener("click", nextTidy);
document.getElementById("tidy-sum").addEventListener("click", summarizeIncoming);
document.getElementById("tidy").addEventListener("click", e => {
  if (e.target.id === "tidy") closeTidy();
});
document.getElementById("tidy").addEventListener("change", e => {
  const box = e.target.closest(".tidy-pick");
  if (!box || !STATE.tidy) return;
  const i = Number(box.dataset.i);
  if (box.checked) STATE.tidy.picked.add(i); else STATE.tidy.picked.delete(i);
  paintTidy();
  const again = document.querySelector(`.tidy-pick[data-i="${i}"]`);
  if (again) again.focus();   // repainting must not throw keyboard users back to the top
});


document.getElementById("insider-find-close")
  .addEventListener("click", closeInsiderFind);
document.getElementById("insider-find").addEventListener("click", e => {
  if (e.target.id === "insider-find") closeInsiderFind();
  const add = e.target.closest(".add-btn");
  if (add) addFoundCompany(add);
});

document.addEventListener("keydown", e => {
  if (tidyOpen()){
    if (e.key === "Escape"){ closeTidy(); return; }
    trapFocus(e, "tidy");
    return;   // the dialog owns the keyboard while it is up
  }
  if (insiderFindOpen()){
    if (e.key === "Escape"){ closeInsiderFind(); return; }
    trapFocus(e, "insider-find");
    return;   // the dialog owns the keyboard while it is up
  }
  if (settingsOpen()){
    if (e.key === "Escape"){ closeSettings(); return; }
    trapFocus(e);
    return;   // the dialog owns the keyboard while it is up
  }
  // Alt+← matches the browser's own back gesture; the app owns it because the
  // page never navigates, so the browser's history is empty.
  if (e.key === "Enter" && e.target.closest && e.target.closest(".gnode")){
    openGraphNode(e.target.closest(".gnode"));
    return;
  }
  if (e.altKey && e.key === "ArrowLeft"){ e.preventDefault(); goBack(); }
});

// The search/filter/add-company controls only apply to the data tabs; hide them
// on the Alarms tab, which has its own settings form.
function applyViewChrome(){
  // Both of these tabs have their own controls; the shared filter row means
  // nothing on either.
  const ownControls = STATE.view === "alarms" || STATE.view === "interviews"
    || STATE.view === "notifications"
    || STATE.view === "chart" || STATE.view === "graph" || STATE.view === "stakes";
  document.body.classList.toggle("chart-view", STATE.view === "chart");
  hideAdder();
  document.querySelectorAll("header .controls").forEach(el => { el.style.display = ownControls ? "none" : ""; });
  document.getElementById("q").placeholder = STATE.view === "insiders"
    ? "Filter by insider name, company, or ticker…"
    : "Filter by company, ticker, or insider name…";
  syncBackBtn();
}

// A reload mid-fetch used to paint a quiet page: polling starts only from the
// button, so an already-running job was invisible until the next click.
async function resumeRefresh(){
  try {
    const d = await (await fetch("/api/refresh/status")).json();
    if (!d.running) return;
    setRefreshing(true, d.message || "Fetching…");
    if (!pollTimer) pollTimer = setInterval(pollRefresh, 1500);
    pollRefresh();
  } catch (e) { /* the page still loads if the status call fails */ }
}

// A launch that found an older InSight still running opens it with ?updated=1.
// Dropped from the address, so a reload after the restart does not repeat it.
function showUpdated(search){
  if (!new URLSearchParams(search).has("updated")) return;
  document.getElementById("updated").textContent =
    "InSight was updated. Restart to finish: close all its windows, then open it again.";
  history.replaceState(null, "", "/");
}

// Alarms and notes first, so the 🔔 and 📝 buttons render their state on the
// very first paint instead of flipping on a second pass.
watchSystemTheme();
showUpdated(location.search);
Promise.all([loadAlarms(), loadNotes(), loadNicknames(), loadTheme(), loadAutostart(), loadStorage()]).then(() => {
  load();
  resumeRefresh();
});
