// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

/* ---- per-company notes -------------------------------------------------- */
// Your own research, kept above the company's activity. Stored server-side as
// plain text (see insight/notes.py); the bullets are purely a UI convention —
// one "• " per line — so the note stays readable if ever opened by hand.
const BULLET = "• ";
const noteKey = (ex, tk) => `${(ex||"").toUpperCase()}:${(tk||"").toUpperCase()}`;

/* ---- insider nicknames ---------------------------------------------------
   The name the user knows an insider by ("Eric Sprott" for a numbered Ontario
   company). Shown beside the filed name, never instead of it: the filed name
   is what SEDI and the SEC search on, and what every link and alarm keys on. */
const nickKey = n => (n||"").trim().replace(/\s+/g, " ").toUpperCase();
const nickOf = n => STATE.nicknames[nickKey(n)] || "";
const nameHtml = n => nickOf(n)
  ? `${esc(nickOf(n))} <span class="aka">(${esc(n)})</span>` : esc(n);

async function loadNicknames(){
  try {
    const d = await (await fetch("/api/nicknames")).json();
    STATE.nicknames = d.nicknames || {};
  } catch(e){ STATE.nicknames = {}; }   // optional, like notes
}

async function editNickname(name){
  const nick = window.prompt(
    `What do you call ${name}? Shown beside the filed name and found by search. Leave empty to remove.`,
    nickOf(name));
  if (nick === null) return;
  try {
    const r = await fetch("/api/nicknames", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({name, nickname: nick})
    });
    const d = await r.json();
    if (!d.saved){ toast(d.msg || "Nickname not saved."); return; }
    await loadNicknames();
    // Search reads the precomputed haystacks, so they must learn the new name.
    if (STATE.data) indexCompanies(STATE.data);
    if (STATE.insiders) indexInsiders(STATE.insiders);
    render();
  } catch(e){ toast("Nickname save failed: " + e.message); }
}

async function loadNotes(){
  try {
    const d = await (await fetch("/api/notes")).json();
    STATE.notes = d.notes || {};
  } catch(e){ STATE.notes = {}; }   // notes are optional — never block the feed
}

// Every non-blank line gets exactly one bullet, so pasted text and hand-typed
// text end up looking the same.
function bulletize(text){
  return (text||"").split("\n")
    .map(stripBullet)
    .filter(l => l !== "")
    .map(l => BULLET + l).join("\n");
}

// Drop indentation and any bullet marker the line already carries, so a line
// is never double-bulleted and pasted text lands flush.
const stripBullet = l => l.replace(/^\s*(?:[•\-*]\s*)?/, "").trim();

const noteLines = text => (text||"").split("\n").map(stripBullet).filter(Boolean);

/* ---- repeated points in a note -------------------------------------------
   Interview bullets pile up, and two interviews often make the same point.
   A bullet's words are compared without its "[Speaker - Date]" tag, and
   without short filler words ("the", "has", "of"), which would otherwise make
   "has cash of $50M" repeat "has debt of $50M". Numbers always count. */
const pointText = line =>
  stripBullet(line).replace(/^\[[^\]]*\]\s*/, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const pointWords = line => new Set(
  (stripBullet(line).replace(/^\[[^\]]*\]\s*/, "").toLowerCase().match(/[\p{L}\p{N}]+/gu) || [])
    .filter(w => w.length > 3 || /\d/.test(w)));

// Two bullets are near repeats when nearly all the words of the shorter one are
// in the other. Under four words is too little to judge (exact repeats aside).
function samePoint(a, b){
  const small = a.size <= b.size ? a : b, big = small === a ? b : a;
  if (small.size < 4) return false;
  let shared = 0;
  for (const w of small) if (big.has(w)) shared++;
  return shared / small.size >= 0.8;
}

/* Suggested removals for one note: [{drop, keep, exact}], indexes into
   noteLines(text). Of a pair, the bullet that says less goes; on a tie the
   later one, so the first time a point was made stays. Only suggestions: the
   user confirms each one in the tidy dialog. */
function noteRepeats(text){
  const lines = noteLines(text), words = lines.map(pointWords), out = [];
  const plain = lines.map(pointText);
  const gone = new Set();
  for (let j = 0; j < lines.length; j++){
    for (let i = 0; i < j; i++){
      if (gone.has(i)) continue;
      const exact = plain[i] === plain[j];
      if (!exact && !samePoint(words[i], words[j])) continue;
      const drop = !exact && words[i].size < words[j].size ? i : j;
      out.push({drop, keep: drop === i ? j : i, exact});
      gone.add(drop);
      if (drop === j) break;
    }
  }
  return out.sort((a, b) => a.drop - b.drop);
}

// render() runs on every keystroke in the filter box; a note only changes on save.
const repeatsSeen = new Map();
function noteRepeatsCached(text){
  if (!repeatsSeen.has(text)) repeatsSeen.set(text, noteRepeats(text));
  return repeatsSeen.get(text);
}

function noteBtn(c){
  const k = noteKey(c.exchange, c.ticker);
  const has = !!STATE.notes[k], open = STATE.notesOpen.has(k);
  return `<button class="note-btn${has?' on':''}" data-nk="${esc(k)}"
    data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}"
    title="${open ? 'Close the note' : (has ? 'Edit your note' : 'Add a note about this company')}">📝</button>`;
}

function renderNote(c){
  const k = noteKey(c.exchange, c.ticker);
  const saved = STATE.notes[k] || "";
  if (!STATE.notesOpen.has(k)){
    if (!saved) return "";
    const n = noteRepeatsCached(saved).length;
    const tidy = n ? `<button class="note-tidy" data-nk="${esc(k)}" data-exch="${esc(c.exchange)}"
      data-ticker="${esc(c.ticker)}" data-name="${esc(c.issuer_name)}"
      title="Review the bullets that repeat another one, and remove the ones you pick"
      >🧹 ${n} repeated ${n === 1 ? "point" : "points"}</button>` : "";
    const sum = noteLines(saved).length >= SUMMARY_MIN ? `<button class="note-tidy note-sum"
      data-nk="${esc(k)}" data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}"
      data-name="${esc(c.issuer_name)}"
      title="Ask the AI engine (chosen on the Interviews tab) for a shorter note keeping the insights, insider moves and each speaker's view. You confirm every bullet."
      >✨ Summarize</button>` : "";
    return `<div class="note-bar"><ul class="note-view">${
      noteLines(saved).map(l => `<li>${esc(l)}</li>`).join("")}</ul>${tidy}${sum}</div>`;
  }
  const draft = STATE.noteDraft[k] !== undefined ? STATE.noteDraft[k] : (saved || BULLET);
  return `<div class="note-bar editing">
    <textarea class="note-ta" rows="4" data-nk="${esc(k)}"
      placeholder="What matters about this company…"
      aria-label="Note for ${esc(c.issuer_name)}">${esc(draft)}</textarea>
    <div class="note-actions">
      <span class="note-hint">Enter starts a new bullet · Ctrl+Enter saves</span>
      <button class="note-cancel" data-nk="${esc(k)}">Cancel</button>
      <button class="note-save" data-nk="${esc(k)}"
        data-exch="${esc(c.exchange)}" data-ticker="${esc(c.ticker)}">Save</button>
    </div>
  </div>`;
}

async function saveNote(ds){
  const k = ds.nk;
  const ta = document.querySelector(`.note-ta[data-nk="${CSS.escape(k)}"]`);
  const text = bulletize(ta ? ta.value : (STATE.noteDraft[k] || ""));
  try {
    const r = await fetch("/api/notes", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({exchange: ds.exch, ticker: ds.ticker, text})
    });
    const d = await r.json();
    if (!d.saved){ toast(d.msg || "Note not saved."); return; }
    if (text) STATE.notes[k] = text; else delete STATE.notes[k];
    delete STATE.noteDraft[k];
    STATE.notesOpen.delete(k);
    render();
  } catch(e){ toast("Note save failed: " + e.message); }
}

/* The tidy dialog: the whole note as a diff. Each repeated bullet is a "−"
   line with a box to tick, under the line it repeats; nothing is removed
   unless its box is ticked, and nothing is saved until "Remove" is pressed. */
function renderTidy(text, picked){
  const lines = noteLines(text), sugg = noteRepeats(text);
  const byDrop = new Map(sugg.map(s => [s.drop, s]));
  const rows = lines.map((l, i) => {
    const s = byDrop.get(i), n = i + 1;
    if (!s) return `<li class="tidy-row"><span class="tidy-n">${n}</span>
      <span class="tidy-mark"> </span><span class="tidy-text">${esc(l)}</span></li>`;
    const on = picked.has(i);
    return `<li class="tidy-row drop${on ? " on" : ""}"><span class="tidy-n">${n}</span>
      <span class="tidy-mark">−</span>
      <label class="tidy-text"><input type="checkbox" class="tidy-pick" data-i="${i}"${on ? " checked" : ""}>
        <span>${esc(l)}</span>
        <span class="tidy-why">${s.exact ? "the same as" : "says the same as"} line ${s.keep + 1}</span>
      </label></li>`;
  }).join("");
  return `<p class="hint">Tick each bullet you want removed. The rest stay as they are.</p>
    <ol class="tidy-diff">${rows}</ol>`;
}

/* A summary suggestion as a diff: every bullet of today's note as a "−" line,
   then the model's bullets as "+" lines, each with a box. A bullet that names
   a speaker tag or a number the note does not have starts unticked, with the
   reason under it. Nothing changes until "Replace note" is pressed. */
function renderSummary(text, proposal, picked){
  const old = noteLines(text).map(l => `<li class="tidy-row drop"><span class="tidy-mark">−</span>
    <span class="tidy-text">${esc(l)}</span></li>`).join("");
  const add = proposal.map((b, i) => `<li class="tidy-row add${picked.has(i) ? " on" : ""}">
    <span class="tidy-mark">+</span>
    <label class="tidy-text"><input type="checkbox" class="tidy-pick" data-i="${i}"${picked.has(i) ? " checked" : ""}>
      <span>${esc(b.text)}</span>
      ${(b.warn || []).length ? `<span class="tidy-why">⚠ ${esc(b.warn.join("; "))}</span>` : ""}
    </label></li>`).join("");
  return `<p class="hint">The note would be replaced by the ticked + bullets. Untick any
      you do not want. The current note is kept in notes-replaced.jsonl.</p>
    <ol class="tidy-diff">${old}</ol><ol class="tidy-diff">${add}</ol>`;
}

/* Of `lines`, each one from index `from` on that repeats an earlier line, as
   {index: earlier index}. For an interview's new bullets against the note. */
function repeatsEarlier(lines, from){
  const words = lines.map(pointWords), plain = lines.map(pointText), out = new Map();
  for (let j = from; j < lines.length; j++)
    for (let i = 0; i < j; i++)
      if (plain[i] === plain[j] || samePoint(words[i], words[j])){ out.set(j, i); break; }
  return out;
}

/* An interview's bullets on their way into a note: the note as it is now,
   then each new bullet as a "+" line with a box. One that repeats a line
   above starts unticked and says which. */
function renderIncoming(existing, incoming, picked){
  const old = noteLines(existing), all = old.concat(incoming.map(stripBullet));
  const rep = repeatsEarlier(all, old.length);
  const rows = all.map((l, k) => {
    const n = k + 1;
    if (k < old.length) return `<li class="tidy-row"><span class="tidy-n">${n}</span>
      <span class="tidy-mark"> </span><span class="tidy-text">${esc(l)}</span></li>`;
    const i = k - old.length, on = picked.has(i);
    return `<li class="tidy-row add${on ? " on" : ""}"><span class="tidy-n">${n}</span>
      <span class="tidy-mark">+</span>
      <label class="tidy-text"><input type="checkbox" class="tidy-pick" data-i="${i}"${on ? " checked" : ""}>
        <span>${esc(l)}</span>
        ${rep.has(k) ? `<span class="tidy-why">repeats line ${rep.get(k) + 1}</span>` : ""}
      </label></li>`;
  }).join("");
  return `<p class="hint">${old.length ? "The note as it is now, then the" : "The"} new bullets (+).
      Untick any you do not want; one that repeats a line above starts unticked.</p>
    <ol class="tidy-diff">${rows}</ol>`;
}

// The note an incoming review would save: today's note plus the ticked bullets.
const incomingText = t => noteLines(t.stored).concat(
  t.incoming.filter((_, i) => t.picked.has(i)).map(stripBullet)).map(l => BULLET + l).join("\n");

// "+ Add comments" / "+ Add company & comments" on the Interviews tab.
async function openIncoming(videoId, company, add){
  const v = (STATE.interviews || []).find(x => x.video_id === videoId);
  const c = v && (v.companies || []).find(x => x.name === company);
  if (!c) return;
  let d;
  try {
    d = await (await fetch("/api/interviews/preview", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({video_id: videoId, company})
    })).json();
  } catch(e){ toast("Could not reach the app: " + e.message); return; }
  if (!d.ok){ toast(d.msg || "Could not open these comments."); return; }
  const all = noteLines(d.existing).concat(d.bullets.map(stripBullet));
  const rep = repeatsEarlier(all, noteLines(d.existing).length);
  const picked = new Set(d.bullets.map((_, i) => i).filter(i => !rep.has(i + all.length - d.bullets.length)));
  STATE.tidyTotal = 1;
  openTidy({nk: noteKey(d.exchange, d.ticker), exch: d.exchange, ticker: d.ticker, name: c.name},
    "incoming", [], {text: d.existing, stored: d.existing, incoming: d.bullets, picked,
      submit: {videoId, company, add: add ? {name: c.name, exchange: c.exchange, ticker: c.ticker} : null}});
}

// Summarize the note together with the ticked new bullets, before anything is saved.
function summarizeIncoming(){
  const t = STATE.tidy; if (!t || t.mode !== "incoming") return;
  const back = {...t, picked: new Set(t.picked)};
  Object.assign(t, {mode: "summary", text: incomingText(t), proposal: [], picked: new Set(),
                    loading: true, error: null, back});
  document.getElementById("tidy-title").textContent = "Summarize: " + t.name;
  paintTidy();
  fetchSummary(t);
}

const companyNameOf = key => {
  const c = ((STATE.data || {}).companies || []).find(x => noteKey(x.exchange, x.ticker) === key);
  return c ? c.issuer_name : key;
};

// Companies whose note is long enough to summarize, for the Settings run.
const longNotes = () => Object.keys(STATE.notes)
  .filter(k => noteLines(STATE.notes[k]).length >= SUMMARY_MIN)
  .sort()
  .map(k => { const [exch, ticker] = k.split(":"); return {nk:k, exch, ticker, name: companyNameOf(k)}; });
const SUMMARY_MIN = 8;   // matches note_summary.MIN_BULLETS

function openTidy(ds, mode = "repeats", queue = [], extra = {}){
  const text = STATE.notes[ds.nk] || "";
  STATE.tidy = {key: ds.nk, exch: ds.exch, ticker: ds.ticker, name: ds.name || ds.nk,
                text, mode, queue, picked: new Set(), proposal: [], loading: mode === "summary", ...extra};
  const of = STATE.tidyTotal > 1 ? ` (${STATE.tidyTotal - queue.length} of ${STATE.tidyTotal})` : "";
  const add = STATE.tidy.submit && STATE.tidy.submit.add;
  document.getElementById("tidy-title").textContent =
    (mode === "summary" ? "Summarize: " : mode === "repeats" ? "Repeated points: "
      : add ? "Add to your watchlist: " : "Add comments: ") + STATE.tidy.name + of;
  paintTidy();
  document.getElementById("tidy").classList.remove("hidden");
  document.getElementById("tidy-close").focus();
  if (mode === "summary") fetchSummary(STATE.tidy);
}

// Per company from its note, or every long note in turn from Settings.
function startSummaries(list){
  if (!list.length){ toast(`No note has ${SUMMARY_MIN} or more bullets.`); return; }
  STATE.tidyTotal = list.length;
  openTidy(list[0], "summary", list.slice(1));
}

async function fetchSummary(t){
  let d;
  try {
    d = await (await fetch("/api/notes/summarize", {
      method:"POST", headers:{"Content-Type":"application/json"},
      // A draft under review is sent; otherwise the server reads the saved note.
      body: JSON.stringify({exchange: t.exch, ticker: t.ticker, name: t.name,
                            text: t.back ? t.text : undefined})
    })).json();
  } catch(e){ d = {ok:false, msg: "Could not reach the app: " + e.message}; }
  if (STATE.tidy !== t) return;              // skipped or closed while it ran
  t.loading = false;
  if (!d.ok){ t.error = d.msg || "Could not summarize."; paintTidy(); return; }
  t.text = d.previous;                       // what the model read is what gets replaced
  t.proposal = d.bullets || [];
  t.proposal.forEach((b, i) => { if (!(b.warn || []).length) t.picked.add(i); });
  paintTidy();
}

function paintTidy(){
  const t = STATE.tidy;
  const sum = t.mode === "summary";
  const inc = t.mode === "incoming";
  document.getElementById("tidy-body").innerHTML =
    inc ? renderIncoming(t.stored, t.incoming, t.picked)
    : !sum ? renderTidy(t.text, t.picked)
    : t.loading ? `<p class="hint">Summarizing ${esc(t.name)}… this can take a minute.</p>`
    : t.error ? `<p class="hint">⚠ ${esc(t.error)}</p>`
    : renderSummary(t.text, t.proposal, t.picked);
  const go = document.getElementById("tidy-apply"), n = t.picked.size;
  go.disabled = !n;
  const bl = `${n} ${n === 1 ? "bullet" : "bullets"}`;
  go.textContent = inc ? (t.submit.add ? `Add company with ${bl}` : `Add ${bl}`)
    : sum ? (n ? `${t.back ? "Save" : "Replace"} note with ${bl}` : "Replace note")
    : (n ? `Remove ${bl}` : "Remove");
  const skip = document.getElementById("tidy-skip");
  skip.classList.toggle("hidden", !sum);
  skip.textContent = t.back ? "Back to the new bullets"
    : t.queue.length ? "Keep this note, next company" : "Keep the note as it is";
  const sumBtn = document.getElementById("tidy-sum");
  sumBtn.classList.toggle("hidden", !(inc && noteLines(t.stored).length + n >= SUMMARY_MIN));
}

function closeTidy(){
  document.getElementById("tidy").classList.add("hidden");
  STATE.tidy = null; STATE.tidyTotal = 0;
}
function tidyOpen(){ return !document.getElementById("tidy").classList.contains("hidden"); }

// Next company of a Settings run, or done.
function nextTidy(){
  if (STATE.tidy && STATE.tidy.back){         // from a summary back to the review it came from
    STATE.tidy = STATE.tidy.back;
    document.getElementById("tidy-title").textContent =
      (STATE.tidy.submit.add ? "Add to your watchlist: " : "Add comments: ") + STATE.tidy.name;
    paintTidy(); return;
  }
  const q = STATE.tidy ? STATE.tidy.queue : [];
  if (q.length) openTidy(q[0], "summary", q.slice(1));
  else { closeTidy(); render(); }
}

async function applyTidy(){
  const t = STATE.tidy; if (!t || !t.picked.size) return;
  const kept = t.mode === "incoming" ? noteLines(incomingText(t))
    : t.mode === "summary" ? t.proposal.filter((_, i) => t.picked.has(i)).map(b => stripBullet(b.text))
    : noteLines(t.text).filter((_, i) => !t.picked.has(i));
  const text = kept.map(l => BULLET + l).join("\n");
  // `previous`: the server refuses if the note changed since (an interview
  // may have added bullets) and keeps the replaced text. Under review, it is
  // the saved note, not the draft shown.
  const previous = t.stored !== undefined ? t.stored : t.text;
  const s = t.submit;
  const url = !s ? "/api/notes" : s.add ? "/api/interviews/add" : "/api/interviews/apply";
  const body = !s ? {exchange: t.exch, ticker: t.ticker, text, previous}
    : {video_id: s.videoId, company: s.company, text, previous, ...(s.add || {})};
  try {
    const r = await fetch(url, {
      method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(body)
    });
    const d = await r.json();
    if (!(s && s.add ? d.added : d.saved)){ toast(d.msg || "Note not saved."); return; }
    toast(s ? (s.add ? `${t.name} added with its comments.` : `${t.name}: comments added.`)
      : t.mode === "summary" ? `${t.name}: note replaced.`
      : `Removed ${t.picked.size} repeated ${t.picked.size === 1 ? "bullet" : "bullets"}.`);
    if (s){ STATE.tidy.back = null; await Promise.all([loadInterviews(), loadNotes()]); }
    else if (text) STATE.notes[t.key] = text; else delete STATE.notes[t.key];
    if (s && s.add) STATE.data = null;        // the Companies tab gains a company
    nextTidy();
  } catch(e){ toast("Note save failed: " + e.message); }
}
