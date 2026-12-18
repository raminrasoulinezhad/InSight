// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

function renderInterviews(){
  const vids = STATE.interviews || [];
  const found = vids.reduce((n, v) => n + (v.companies || []).length, 0);
  setStats(vids.length, "interviews", found, "companies discussed",
           vids.filter(v => (v.companies||[]).some(c => c.on_watchlist)).length, "touch your watchlist");
  document.getElementById("datameta").textContent = "interviews you have added";
  document.getElementById("foot").textContent =
    "Bullets are what the speaker said, not fact. Adding them opens a review first: drop repeats, or summarize them with the note.";

  const eng = STATE.ivEngine;
  const opt = (value, label, current, can) => {
    const off = can && !can.ok;
    return `<option value="${value}"${value === current ? " selected" : ""}${off ? " disabled" : ""}
      ${off ? `title="${esc(can.why)}"` : ""}>${label}${off ? " (not set up)" : ""}</option>`;
  };
  const adder = `<div class="iv-add">
      <input id="iv-url" type="url" placeholder="Paste a YouTube interview link…"
             aria-label="YouTube interview link" />
      <select id="iv-engine" aria-label="Who reads the interview"
              title="Free models: OpenRouter's free keys. Claude Code: your Claude plan, same steps. Claude Code agent: one run that looks names up and searches the web itself.">
        ${IV_ENGINES.map(([v, l]) => opt(v, l, eng.interview_engine, STATE.ivEngines[v])).join("")}
      </select>
      ${eng.interview_engine === "free" ? "" : `<select id="iv-model" aria-label="Claude model">
        ${["sonnet", "opus", "haiku"].map(m => opt(m, m[0].toUpperCase() + m.slice(1), eng.claude_model)).join("")}
      </select>`}
      <button id="iv-go" class="primary">Analyse</button>
    </div>${engineHint(eng.interview_engine, STATE.ivEngines)}`;

  const err = STATE.interviewError
    ? `<div class="panel iv-error"><h3>⚠ That interview could not be read</h3>
         <p class="hint">${esc(STATE.interviewError)}</p></div>`
    : "";

  const queue = ivQueueHtml(STATE.ivQueue);
  const body = vids.length
    ? vids.map(interviewCard).join("")
    : queue ? "" : `<div class="nodata">No interviews yet. Paste a YouTube link above to read one.</div>`;

  document.getElementById("feed").innerHTML = adder + err + queue + body;
  wireInterviews();
}

// Who reads an interview. Values match settings.ENGINES.
const IV_ENGINES = [
  ["free", "Free models"],
  ["claude", "Claude Code"],
  ["claude_agent", "Claude Code agent"],
];

// "Claude Code agent · opus" for a card or queue row; the free engine needs no model.
function engineLabel(engine, model){
  const hit = IV_ENGINES.find(([v]) => v === engine);
  if (!hit) return "";
  return engine === "free" ? hit[1] : `${hit[1]} · ${model || "sonnet"}`;
}

// Why the chosen engine cannot run here, and what fixes it. Empty when it can,
// or when the server has not said yet (an older server says nothing).
function engineHint(engine, engines){
  const can = (engines || {})[engine];
  return can && !can.ok ? `<p class="hint iv-engine-hint">${esc(can.why)}</p>` : "";
}

function setIvEngine(patch){
  STATE.ivEngine = {...STATE.ivEngine, ...patch};
  fetch("/api/settings", {
    method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify(STATE.ivEngine)
  }).catch(() => toast("Could not save the choice; it applies until you reload."));
  ivRedraw();
}

// Links being read, waiting, or failed. Each is read in the background, so the
// box above stays free for the next link.
function ivQueueHtml(jobs){
  if (!jobs || !jobs.length) return "";
  const row = j => {
    const what = esc(j.title || j.url || j.video_id);
    if (j.state === "failed") return `<li class="iv-job">⚠ ${what}: ${esc(j.message)}
        <button class="iv-forget" data-video="${esc(j.video_id)}" title="Dismiss">✕</button></li>`;
    const icon = j.state === "running" ? "⏳" : "…";
    return `<li class="iv-job">${icon} ${what} <span class="iv-heard">${esc(j.message)}
      · ${esc(engineLabel(j.engine, j.model))}</span></li>`;
  };
  return `<div class="panel"><ul class="iv-bullets">${jobs.map(row).join("")}</ul></div>`;
}

function ivActive(jobs){
  return (jobs || []).some(j => j.state === "queued" || j.state === "running");
}

// A card's video link, rebuilt from the id rather than the pasted text, which
// only had to contain an id and so could have been a javascript: link.
function watchUrl(videoId){
  return "https://www.youtube.com/watch?v=" + encodeURIComponent(String(videoId || ""));
}

// What read this card: the engine for a Claude Code run, the model otherwise.
function cardEngine(v){
  if (v.route === "claude-code") return engineLabel("claude", v.model);
  if (v.route === "claude-code-agent") return engineLabel("claude_agent", v.model);
  return v.model || "";
}

function interviewCard(v){
  const known = (v.companies || []).filter(c => c.on_watchlist);
  const news  = (v.companies || []).filter(c => !c.on_watchlist);
  return `<div class="card">
    <div class="iv-head">
      <div>
        <div class="iv-speaker">${esc(v.speaker || "Unattributed")}</div>
        <div class="iv-meta">${esc(v.title || v.video_id)}</div>
        <div class="iv-meta">
          <a href="${extLink(watchUrl(v.video_id))}" target="_blank" rel="noopener">watch ↗</a>
          · ${esc(v.published || (v.fetched || "").slice(0, 10))} · ${esc(cardEngine(v))}
        </div>
      </div>
      <button class="iv-forget" data-video="${esc(v.video_id)}" title="Remove this interview">✕</button>
    </div>
    ${known.map(c => companyBlock(v, c, false)).join("")}
    ${news.length ? `<div class="iv-suggested">
        <h4>Add suggested companies (${news.length})</h4>
        <p class="hint">Discussed here but not on your watchlist. Adding one puts it on the
           watchlist and files these comments against it.</p>
        ${news.map(c => companyBlock(v, c, true)).join("")}
      </div>` : ""}
  </div>`;
}

// The facts beside a company's name: where it comes up in the video, whether the
// guest holds it, and how sure the name is. A name the model was unsure of and no
// lookup settled is said so, since + Add would file comments under a guess.
function ivExtras(c){
  const bits = [];
  if (c.at) bits.push(`<a href="${extLink(c.at)}" target="_blank" rel="noopener">▶ ${esc(ivClock(c.t))}</a>`);
  if (c.position) bits.push(`guest ${esc(c.position)} it`);
  if (c.checked) bits.push(`name ${esc(c.checked)}`);
  else if (c.name_confidence === "low") bits.push(`name unsure${c.clue ? ": " + esc(c.clue) : ""}`);
  return bits.map(b => ` <span class="iv-heard">· ${b}</span>`).join("");
}

function ivClock(t){
  const s = Math.max(0, Math.floor(Number(t) || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

// A followed company's name opens it on the Companies tab. The watchlist's
// exchange code wins (TSE vs TSXV), or the jump would land on nothing.
function ivCompanyLink(c){
  const w = ((STATE.data || {}).companies || []).find(x =>
    x.issuer_name === (c.matched_name || c.name) || (c.ticker && x.ticker === c.ticker));
  return coLink(w ? w.exchange : c.exchange, w ? w.ticker : c.ticker, c.name);
}

function companyBlock(v, c, suggested){
  const tag = [c.exchange, c.ticker].filter(Boolean).join(":");
  const heard = c.heard_as && c.heard_as !== c.name ? ` <span class="iv-heard">heard as “${esc(c.heard_as)}”</span>` : "";
  const label = c.matched_name && c.matched_name !== c.name ? ` <span class="iv-heard">→ ${esc(c.matched_name)}</span>` : "";
  const btn = c.applied
    ? `<span class="iv-applied">✓ added to notes</span>`
    : suggested
      ? `<button class="iv-suggest-btn" data-video="${esc(v.video_id)}" data-company="${esc(c.name)}"
                 ${c.exchange && c.ticker ? "" : "disabled title='No listing was found, so there is nothing to add it as'"}>
           + Add company &amp; comments</button>`
      : `<button class="iv-apply" data-video="${esc(v.video_id)}" data-company="${esc(c.name)}">
           + Add comments to notes</button>`;
  return `<div class="iv-co">
    <div class="iv-co-name">${suggested ? esc(c.name) + (tag ? ` <span class="iv-heard">${esc(tag)}</span>` : "")
      : ivCompanyLink(c)}${heard}${label}${ivExtras(c)}</div>
    <ul class="iv-bullets">${(c.bullets || []).map(b => `<li>${esc(b)}</li>`).join("")}</ul>
    <div class="iv-actions">${btn}</div>
  </div>`;
}

function wireInterviews(){
  const go = document.getElementById("iv-go");
  const box = document.getElementById("iv-url");
  if (go) go.addEventListener("click", () => startInterview(box.value));
  if (box) box.addEventListener("keydown", e => { if (e.key === "Enter") startInterview(box.value); });
  const engSel = document.getElementById("iv-engine");
  if (engSel) engSel.addEventListener("change", () => setIvEngine({interview_engine: engSel.value}));
  const modelSel = document.getElementById("iv-model");
  if (modelSel) modelSel.addEventListener("change", () => setIvEngine({claude_model: modelSel.value}));

  document.querySelectorAll(".iv-forget").forEach(b => b.addEventListener("click", async () => {
    await fetch("/api/interviews?video=" + encodeURIComponent(b.dataset.video), {method:"DELETE"});
    await loadInterviews(); render();
  }));
  document.querySelectorAll(".iv-apply").forEach(b =>
    b.addEventListener("click", () => openIncoming(b.dataset.video, b.dataset.company, false)));
  document.querySelectorAll(".iv-suggest-btn").forEach(b =>
    b.addEventListener("click", () => openIncoming(b.dataset.video, b.dataset.company, true)));
}

async function startInterview(url){
  if (!String(url || "").trim()) { toast("Paste a YouTube link first."); return; }
  try {
    const r = await fetch("/api/interviews", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({url, engine: STATE.ivEngine.interview_engine,
                            model: STATE.ivEngine.claude_model})
    });
    const d = await r.json();
    if (!d.started){
      STATE.interviewError = d.msg || d.message || "That link could not be queued.";
      render();
      return;
    }
    STATE.interviewError = null;
    STATE.ivEngines = d.engines || {};
    STATE.ivQueue = d.queue || [];
    render();                                  // clears the box, ready for the next link
    ivWatch();
  } catch(e){
    STATE.interviewError = "Could not reach the app: " + e.message;
    render();
  }
}

// Poll only while something is waiting or being read, and redraw only when
// what is shown changed, so a half-typed link is not wiped every 2 seconds.
let ivTimer = null;
function ivWatch(){
  if (ivTimer || !ivActive(STATE.ivQueue)) return;
  ivTimer = setInterval(async () => {
    const before = JSON.stringify([STATE.ivQueue, STATE.interviews.length]);
    await loadInterviews(true);
    if (!ivActive(STATE.ivQueue)){ clearInterval(ivTimer); ivTimer = null; }
    if (JSON.stringify([STATE.ivQueue, STATE.interviews.length]) !== before
        && STATE.view === "interviews") ivRedraw();
  }, 2000);
}

// Redraw the tab keeping whatever is in the link box and its focus.
function ivRedraw(){
  const box = document.getElementById("iv-url");
  const typed = box ? box.value : "", focused = box && document.activeElement === box;
  render();
  const again = document.getElementById("iv-url");
  if (again){ again.value = typed; if (focused) again.focus(); }
}

async function loadInterviews(poll = false){
  try {
    const d = await (await fetch("/api/interviews", {poll})).json();
    STATE.interviews = d.videos || [];
    STATE.ivQueue = d.queue || [];
  } catch { STATE.interviews = []; }
  ivWatch();
}

VIEWS.interviews = { what: "interviews", load: () => loadInterviews(), render: renderInterviews };
