// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

function collectNotifySettings(){
  const v = id => document.getElementById(id).value.trim();
  return {
    email: { enabled: document.getElementById("e-en").checked,
      smtp_host:v("e-host"), smtp_port:+v("e-port")||587, username:v("e-user"),
      password:document.getElementById("e-pass").value, from:v("e-from"), to:v("e-to") },
    ntfy: { enabled: document.getElementById("y-en").checked,
      server:v("y-server"), topic:v("y-topic") },
  };
}
async function saveNotifySettings(){
  const msg = document.getElementById("notify-msg");
  try {
    const d = await (await fetch("/api/notify/settings", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(collectNotifySettings())})).json();
    msg.textContent = d.msg || "Saved."; await loadAlarms();
  } catch(e){ msg.textContent = "Save failed: " + e.message; }
}
async function sendNotifyTest(){
  const msg = document.getElementById("notify-msg");
  msg.textContent = "Saving + sending test…";
  try {
    await fetch("/api/notify/settings", { method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(collectNotifySettings()) });
    const d = await (await fetch("/api/notify/test", {method:"POST"})).json();
    msg.textContent = d.msg || (d.ok ? "Sent." : "Failed.");
  } catch(e){ msg.textContent = "Test failed: " + e.message; }
}

/* ---- settings dialog ----------------------------------------------------- */
// One dialog, one page per concern. Appearance is instant and local;
// Notifications is the email/push setup that used to sit on the Alarms tab —
// it is configured once, so it belongs behind a settings door rather than in
// front of the list you actually check.

// `id` must match a [data-theme="id"] block in the stylesheet. DEFAULT_THEME is
// also what :root declares, so the page looks right before any JS runs.
const DEFAULT_THEME = "dark";
// `mode` only groups the picker — ten cards in one undifferentiated grid is a
// worse choice than two labelled shelves, and dark-vs-light is how people
// actually narrow it down.
const THEMES = [
  {id:"dark",      mode:"dark",  name:"Dark",      desc:"The original. Near-black, blue accent."},
  {id:"midnight",  mode:"dark",  name:"Midnight",  desc:"Navy rather than black — softer for late sessions."},
  {id:"terminal",  mode:"dark",  name:"Terminal",  desc:"Trading-desk phosphor: amber on black, monospaced.", icon:"▮"},
  {id:"caramel",   mode:"dark",  name:"Caramel",   desc:"Espresso and warm caramel, for when blue-greys feel cold.", icon:"☕"},
  {id:"chic",      mode:"dark",  name:"Chic",      desc:"Charcoal and champagne — understated, numbers do the talking.", icon:"✦"},
  {id:"light",     mode:"light", name:"Light",     desc:"Clean and bright for daytime reading."},
  {id:"newsprint", mode:"light", name:"Newsprint", desc:"Salmon paper and teal ink, like the financial press."},
  {id:"sage",      mode:"light", name:"Sage",      desc:"Soft green paper with a deep teal accent. Easy on the eyes.", icon:"🌿"},
  {id:"lemon",     mode:"light", name:"Lemon",     desc:"Lemon zest cut with teal. Bright without being loud.", icon:"🍋"},
  {id:"canadian",  mode:"light", name:"Canadian",  desc:"White and flag red, for the home market.", icon:"🍁"},
];
const themeIds = () => THEMES.map(t => t.id);
const isTheme = id => themeIds().includes(id);
const themeMode = id => (THEMES.find(t => t.id === id) || {}).mode;
const themesFor = mode => THEMES.filter(t => t.mode === mode);

const systemPrefersDark = () => {
  try { return matchMedia("(prefers-color-scheme: dark)").matches; }
  catch(e){ return false; }   // no matchMedia — behave as if the OS is light
};

// Which theme should actually be painted, given the stored preference. With
// `auto` on the OS chooses between the user's dark and light picks; otherwise
// it is simply the theme they selected.
function resolveTheme(cfg = STATE.themeCfg){
  const id = cfg.auto
    ? (systemPrefersDark() ? cfg.auto_dark : cfg.auto_light)
    : cfg.theme;
  return isTheme(id) ? id : DEFAULT_THEME;
}

// Paint immediately, then persist. The preference is mirrored into localStorage
// so the next load applies it before first paint (see the boot script in
// <head>); the server copy is the source of truth, so it survives a cleared
// cache and follows you to another browser.
function applyThemeCfg(patch, {persist = true} = {}){
  STATE.themeCfg = {...STATE.themeCfg, ...patch};
  const theme = resolveTheme();
  document.documentElement.setAttribute("data-theme", theme);
  STATE.theme = theme;
  try {
    localStorage.setItem("insight.theme.cfg", JSON.stringify(STATE.themeCfg));
  } catch(e){ /* private mode */ }
  if (persist){
    fetch("/api/settings", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(STATE.themeCfg)
    }).catch(() => toast("Theme applied, but could not be saved."));
  }
  if (STATE.view === "chart") syncChartFrame();
  if (settingsOpen() && STATE.settingsPage === "theme") renderSettings();
}

// Clicking a card means "use this" when following the system is off, and "use
// this for <shelf>" when it is on — which is why the shelves exist at all.
function pickTheme(id){
  if (!isTheme(id)) return;
  applyThemeCfg(STATE.themeCfg.auto
    ? (themeMode(id) === "dark" ? {auto_dark:id} : {auto_light:id})
    : {theme:id});
}

function setFollowSystem(on){
  applyThemeCfg({auto: !!on});
}

async function loadTheme(){
  try {
    const d = await (await fetch("/api/settings")).json();
    // Only take fields the server actually sent. Copying undefined over a good
    // local value would blank the preference on a partial or empty response —
    // and that value is what the boot script reads on the next load.
    const patch = {};
    for (const k of ["theme", "auto_dark", "auto_light"]) if (d[k]) patch[k] = d[k];
    if (typeof d.auto === "boolean") patch.auto = d.auto;
    applyThemeCfg(patch, {persist:false});
    STATE.secContact = d.sec_contact || "";
    if (d.interview_engine) STATE.ivEngine = {
      interview_engine: d.interview_engine, claude_model: d.claude_model || "sonnet"};
  } catch(e){ /* keep whatever localStorage already painted */ }
}

// Repaint when the OS flips between light and dark while the app is open.
//
// The MediaQueryList is held in a module-level binding on purpose: a browser is
// free to collect an unreferenced one, and the listener goes silent with it. An
// inline `matchMedia(...).addEventListener(...)` looks correct and stops working
// at an unpredictable point.
let SYSTEM_DARK_MQ = null;
function resyncSystemTheme(){
  if (STATE.themeCfg.auto && resolveTheme() !== STATE.theme) applyThemeCfg({}, {persist:false});
}
function watchSystemTheme(){
  try {
    SYSTEM_DARK_MQ = matchMedia("(prefers-color-scheme: dark)");
    SYSTEM_DARK_MQ.addEventListener("change", resyncSystemTheme);
  } catch(e){ /* older browser — the choice still applies on next load */ }
  // Belt and braces: not every environment delivers that change event (Chromium
  // under devtools colour-scheme emulation, for one), and an OS that switches on
  // a schedule usually does it while the app is in the background. Re-checking
  // when the tab becomes visible catches up either way, and costs one comparison.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) resyncSystemTheme();
  });
}

// With auto on, each shelf marks its own pick — two ticks, one per mode — and
// the one the OS is currently using is called out so the page you're looking at
// is never a mystery.
function isChosen(t){
  const cfg = STATE.themeCfg;
  if (!cfg.auto) return cfg.theme === t.id;
  return t.mode === "dark" ? cfg.auto_dark === t.id : cfg.auto_light === t.id;
}

function themeCard(t){
  const on = isChosen(t);
  const live = on && STATE.themeCfg.auto && STATE.theme === t.id;
  // The swatch is painted with the theme's OWN variables via data-theme on the
  // preview itself, so it can never drift from the real palette.
  return `
    <button class="theme-card${on?" active":""}" data-theme-id="${esc(t.id)}"
      aria-pressed="${on}" title="${STATE.themeCfg.auto
        ? `Use ${esc(t.name)} when your system is ${t.mode}`
        : `Use the ${esc(t.name)} theme`}">
      <span class="tname">${t.icon ? esc(t.icon)+" " : ""}${esc(t.name)}
        <span class="tick">${live ? "● now" : (on ? "✓" : "")}</span></span>
      <span class="swatch" data-theme="${esc(t.id)}" style="background:var(--bg)">
        <span class="sw-bar" style="background:var(--panel)">
          <span class="dot" style="background:var(--accent)"></span>
          <span class="rule" style="background:var(--line)"></span>
        </span>
        <span class="sw-body">
          <span class="dot" style="background:var(--buy)"></span>
          <span class="dot" style="background:var(--sell)"></span>
          <span class="dot" style="background:var(--inst)"></span>
          <span class="rule" style="background:var(--panel2)"></span>
        </span>
      </span>
      <span class="tdesc">${esc(t.desc)}</span>
    </button>`;
}

function themeShelf(mode, title){
  const auto = STATE.themeCfg.auto;
  const note = auto
    ? `<span class="shelf-note">used when your system is ${mode}</span>`
    : "";
  return `<h4 class="shelf-h">${title}${note}</h4>
    <div class="theme-grid">${themesFor(mode).map(themeCard).join("")}</div>`;
}

function themePage(){
  const auto = STATE.themeCfg.auto;
  return `
    <label class="follow-row">
      <input type="checkbox" id="follow-system" ${auto ? "checked" : ""}>
      <span>
        <b>Match my system</b>
        <span class="settings-hint">${auto
          ? "Switching automatically — right now your system is <b>"
            + (systemPrefersDark() ? "dark" : "light")
            + "</b>. Pick the theme to use for each below."
          : "Follow the light/dark setting of your operating system."}</span>
      </span>
    </label>
    ${themeShelf("dark", "Dark")}
    ${themeShelf("light", "Light")}`;
}

// Same field ids the old Alarms-tab form used, so collectNotifySettings and
// saveNotifySettings keep working unchanged — only the location moved.
function notifyPage(){
  const n = STATE.notify || {email:{},ntfy:{},alarms:[]};
  const e = n.email || {}, y = n.ntfy || {};
  return `
    <p class="settings-hint">How InSight reaches you when an alarm fires. Which
      companies and insiders you're watching is on the <b>Alarms</b> tab.</p>
    <div class="panel">
      <h3>📧 Email (SMTP)</h3>
      <div class="frow"><label>Enabled</label><input type="checkbox" id="e-en" ${e.enabled?"checked":""}></div>
      <div class="frow"><label>SMTP host</label><input type="text" id="e-host" value="${esc(e.smtp_host||"smtp.gmail.com")}"></div>
      <div class="frow"><label>SMTP port</label><input type="number" id="e-port" value="${esc(e.smtp_port||587)}"></div>
      <div class="frow"><label>Username</label><input type="email" id="e-user" value="${esc(e.username||"")}" placeholder="you@example.com"></div>
      <div class="frow"><label>App password</label><input type="password" id="e-pass" value="${esc(e.password||"")}" placeholder="Gmail app password"></div>
      <div class="frow"><label>From</label><input type="email" id="e-from" value="${esc(e.from||"")}" placeholder="(defaults to username)"></div>
      <div class="frow"><label>Send to</label><input type="email" id="e-to" value="${esc(e.to||"")}" placeholder="alerts@you.com"></div>
      <p class="hint">Gmail/Workspace: create an “App password” and use it here (normal password won’t work).</p>
    </div>
    <div class="panel">
      <h3>🔔 Push (ntfy.sh)</h3>
      <div class="frow"><label>Enabled</label><input type="checkbox" id="y-en" ${y.enabled?"checked":""}></div>
      <div class="frow"><label>Server</label><input type="text" id="y-server" value="${esc(y.server||"https://ntfy.sh")}" placeholder="https://ntfy.sh"></div>
      <div class="frow"><label>Topic</label><input type="text" id="y-topic" value="${esc(y.topic||"")}" placeholder="e.g. insight-alerts-pick-your-own"></div>
      <p class="hint">Server is the host only (e.g. <code>https://ntfy.sh</code>) — <b>do not</b> include the topic. The Topic is the full path after the host: for <code>ntfy.sh/insight-alerts-pick-your-own</code>, Server is <code>https://ntfy.sh</code> and Topic is <code>insight-alerts-pick-your-own</code>. Install the ntfy app and “subscribe” to this topic. Pick a long, private topic name.</p>
    </div>
    <div class="frow">
      <button class="btn" id="notify-save">Save settings</button>
      <button class="btn ghost" id="notify-test">Send test</button>
      <span class="meta" id="notify-msg"></span>
    </div>`;
}

/* ---- open at login ------------------------------------------------------- */
// The server writes whatever file this platform already looks for (an XDG
// autostart entry, a launchd agent, a Startup-folder script). The UI only
// reflects it, and shows the path — something that starts itself at login
// should be easy to find and delete by hand, not only through this checkbox.
async function loadAutostart(){
  try { STATE.autostart = await (await fetch("/api/autostart")).json(); }
  catch(e){ STATE.autostart = null; }
}

async function setAutostart(on){
  try {
    const d = await (await fetch("/api/autostart", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({enabled: !!on})
    })).json();
    STATE.autostart = d;
    toast(d.msg || (d.ok ? "Saved." : "Could not change that."));
  } catch(e){ toast("Could not change that: " + e.message); }
  renderSettings();
}

function startupPage(){
  const a = STATE.autostart;
  if (!a) return `<p class="settings-hint">Could not read the startup setting.</p>`;
  if (!a.supported){
    return `<p class="settings-hint">Opening at login isn't supported on this
      system.${a.reason ? " " + esc(a.reason) : ""}</p>`;
  }
  return `
    <p class="settings-hint">Have InSight waiting for you when you sign in.</p>
    <label class="follow-row">
      <input type="checkbox" id="autostart-on" ${a.enabled ? "checked" : ""}>
      <span>
        <b>Open InSight when I log in</b>
        <span class="settings-hint">Starts the app window automatically. Nothing is
          installed system-wide — it is a single file in your own account, and
          unticking this deletes it.</span>
      </span>
    </label>
    <div class="panel">
      <h3>What this does</h3>
      <div class="frow"><label>Runs</label><code class="startup-code">${esc(a.command)}</code></div>
      <div class="frow"><label>${a.enabled ? "File" : "Would write"}</label>
        <code class="startup-code">${esc(a.path)}</code></div>
      <p class="hint">Delete that file at any time to stop it, even without opening InSight.</p>
    </div>`;
}

async function loadStorage(){
  try { STATE.storage = await (await fetch("/api/storage")).json(); }
  catch(e){ STATE.storage = null; }
}

// Records live in one folder. The default is this computer. A path the user
// types is used only after the server has copied every file, checked it, and
// kept a backup. Browser profiles are not part of that copy.
function storagePage(){
  const s = STATE.storage;
  if (!s) return `<p class="settings-hint">Could not read the storage setting.</p>`;
  const current = s.path || s.default || "";
  const pending = s.pending
    ? `<p class="hint">A move did not finish. Starting it again continues from where it stopped.</p>`
    : "";
  return `
    <p class="settings-hint">Records are kept in one folder. Until you choose one,
      that folder is on this computer only. Choose a folder that a cloud app
      already syncs and records are kept there from then on. MEGA, Drive, or
      anything else: InSight only needs the path.</p>
    ${pending}
    <div class="panel">
      <h3>Folder</h3>
      <div class="frow"><label>In use</label><code class="startup-code">${esc(current)}</code></div>
      <div class="frow"><label>New folder</label>
        <input type="text" id="storage-path" value="${esc(s.path || "")}"
          placeholder="/path/to/synced/InSight" spellcheck="false"></div>
      <p class="hint">The parent folder has to exist. The folder itself can be new,
        and it must be empty. A backup is written under
        <code>${esc(s.backups || "")}</code> before anything is copied, and it is
        kept after the move. The new folder is used only after every file matches.</p>
      <p class="hint">Left on this computer: ${esc((s.local || []).join(", "))}.
        A sync client rewriting a live browser profile can corrupt it.
        AI keys stay on this computer too.</p>
      <p class="hint">Notification settings move with the records. Your
        email password does not: it stays on this computer, encrypted.</p>
      <div class="frow">
        <button class="btn" id="storage-move" type="button">Move records to this folder</button>
        <button class="btn ghost" id="storage-local" type="button">Keep them on this computer</button>
        <span class="meta" id="storage-msg"></span>
      </div>
    </div>`;
}

async function submitStorage(toLocal){
  const input = document.getElementById("storage-path");
  const path = toLocal ? null : ((input && input.value) || "").trim();
  if (!toLocal && !path){ toast("Enter a folder path."); return; }
  if (toLocal && STATE.storage && !STATE.storage.path){
    toast("Records are already on this computer.");
    return;
  }
  const where = path || "this computer's own folder";
  if (!window.confirm(
    "Move records to " + where + "?\n\nA backup is taken first. Each file is copied and checked. The new folder is used only after every file matches. Browser profiles stay on this computer."
  )) return;
  const msg = document.getElementById("storage-msg");
  if (msg) msg.textContent = "Copying and checking every file…";
  document.querySelectorAll("#storage-move, #storage-local").forEach(b => { b.disabled = true; });
  try {
    const d = await (await fetch("/api/storage", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({path})
    })).json();
    toast(d.msg || (d.ok ? "Moved." : "Could not move."));
    if (d.current) STATE.storage = d;
  } catch(e){ toast("Could not move: " + e.message); }
  await loadStorage();
  renderSettings();
}

async function loadAi(){
  try { STATE.ai = await (await fetch("/api/ai")).json(); }
  catch(e){ STATE.ai = {error:true}; }
}

// One row per provider. The key field starts empty: a saved key is never sent
// back to the page, only the last four characters, so a refresh cannot leak it.
/* Tokens sent (in) and received (out) by every AI call InSight has made: free
   keys by provider, Claude Code by model. Counted on this computer from the
   providers' own figures, so a provider's dashboard is the final word. */
function tokensPanel(tokens){
  const rows = Object.entries(tokens || {}).sort(([a], [b]) => a.localeCompare(b));
  const n = v => Number(v || 0).toLocaleString();
  if (!rows.length) return `<div class="panel"><b>Token use</b>
    <p class="settings-hint">No AI calls yet. Reading an interview or summarizing a note counts here.</p></div>`;
  const sum = k => rows.reduce((t, [, r]) => t + Number(r[k] || 0), 0);
  const since = rows.map(([, r]) => r.since).filter(Boolean).sort()[0];
  return `<div class="panel"><b>Token use</b>
    <p class="settings-hint">Everything InSight has sent to an AI (in) and received (out)${since ? ` since ${esc(since)}` : ""}.</p>
    <table class="tokens"><thead><tr><th>Used by</th><th>In</th><th>Out</th><th>Calls</th></tr></thead>
      <tbody>${rows.map(([name, r]) => `<tr><td>${esc(name)}</td><td>${n(r.in)}</td>
        <td>${n(r.out)}</td><td>${n(r.calls)}</td></tr>`).join("")}</tbody>
      <tfoot><tr><th>Total</th><th>${n(sum("in"))}</th><th>${n(sum("out"))}</th><th>${n(sum("calls"))}</th></tr></tfoot>
    </table></div>`;
}

function aiPage(){
  const a = STATE.ai;
  if (!a) return `<p class="settings-hint">Loading…</p>`;
  if (a.error) return `<p class="settings-hint">Could not read the AI settings.</p>`;
  const rows = (a.providers || []).map(p => {
    const where = !p.configured ? "No key yet"
      : p.source === "env" ? `Key in .env, ending ${p.hint}`
      : `Key saved on this computer, ending ${p.hint}`;
    return `
      <div class="panel">
        <label class="follow-row">
          <input type="checkbox" class="ai-on" data-ai="${esc(p.id)}" ${p.enabled ? "checked" : ""}>
          <span>
            <b>${esc(p.label)}</b>
            <span class="settings-hint">${esc(p.blurb)}</span>
            <span class="settings-hint">${esc(where)}. Model: ${esc(p.model)}</span>
          </span>
        </label>
        <div class="frow"><label>API key</label>
          <input type="password" class="ai-key" data-ai="${esc(p.id)}"
            placeholder="${p.configured ? "Paste a new key to replace it" : "Paste the key"}"
            spellcheck="false" autocomplete="new-password"></div>
        <div class="frow">
          <button class="btn" type="button" data-ai-save="${esc(p.id)}">Save key</button>
          ${p.source === "settings" ? `<button class="btn ghost" type="button" data-ai-clear="${esc(p.id)}">Remove saved key</button>` : ""}
        </div>
      </div>`;
  }).join("");
  return `
    <p class="settings-hint">Interview analysis sends the transcript to each
      provider you tick, in order, and uses the first one that answers. A key
      you save here is encrypted and stays on this computer. Leave the box empty to keep the key already saved.</p>
    ${a.locked ? `<p class="settings-hint">⚠ ${esc(a.locked)}</p>` : ""}
    ${tokensPanel(a.tokens)}
    ${rows}
    <div class="panel">
      <b>Summarize long notes</b>
      <p class="settings-hint">${longNotes().length} ${longNotes().length === 1 ? "company has" : "companies have"}
        a note of ${SUMMARY_MIN} or more bullets. Go through them one at a time: each
        shows the suggested shorter note as a diff, and you replace or keep it.
        Uses the engine picked on the Interviews tab.</p>
      <div class="frow"><button class="btn" type="button" id="summarize-all"
        ${longNotes().length ? "" : "disabled"}>Review long notes…</button></div>
    </div>`;
}

async function postAi(body){
  try {
    const res = await fetch("/api/ai", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify(body)
    });
    const d = await res.json();
    if (d.providers) STATE.ai = d;
    else await loadAi();
    toast(d.msg || (d.ok ? "Saved." : "Could not save."));
  } catch(e){ toast("Could not save: " + e.message); }
  if (settingsOpen() && STATE.settingsPage === "ai") renderSettings();
}

function sourcesPage(){
  return `
    <p class="settings-hint">US companies come from SEC EDGAR, which asks every
      program for a contact email. InSight sends it only to the SEC. There is no
      account and no key. Leave it empty to use the one in .env, if you have one.</p>
    <div class="panel">
      <div class="frow"><label for="sec-contact">Contact email</label>
        <input type="email" id="sec-contact" value="${esc(STATE.secContact || "")}"></div>
      <div class="frow"><button class="btn" type="button" id="sec-save">Save</button></div>
    </div>`;
}

async function saveSecContact(){
  const value = document.getElementById("sec-contact").value.trim();
  try {
    const d = await (await fetch("/api/settings", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({sec_contact: value})})).json();
    if (d.saved) STATE.secContact = value;
    toast(d.msg || "Could not save.");
  } catch(e){ toast("Could not save: " + e.message); }
}

async function loadSecurity(){
  try { STATE.security = await getJson("/api/security"); } catch(e){ STATE.security = null; }
  document.getElementById("lock").classList.toggle("hidden", !(STATE.security || {}).passphrase);
}

function securityPage(){
  const s = STATE.security;
  if (!s) return `<p class="settings-hint">Could not read the security settings.</p>`;
  const recovery = STATE.recovery ? `
    <div class="panel">
      <b>Write down your recovery key</b>
      <p class="settings-hint">It is shown only now. You need it if this computer's keychain
        is lost, or to open an encrypted backup on another computer. Keep it on paper or in
        a password manager, not beside your backups.</p>
      <code class="startup-code">${esc(STATE.recovery)}</code>
    </div>` : "";
  const field = (id, label, kind) => `<div class="frow"><label for="${id}">${label}</label>
    <input type="password" id="${id}" autocomplete="${kind}"></div>`;
  return `
    <p class="settings-hint">A passphrase keeps other people who use this computer, and other
      devices, out of InSight. It cannot stop a harmful program already running as you.</p>
    ${recovery}
    <div class="panel">
      <b>${s.passphrase ? "Change the passphrase" : "Set a passphrase"}</b>
      ${s.passphrase ? field("pass-current", "Now", "current-password") : ""}
      ${field("pass-new", "New (10+ characters)", "new-password")}
      ${field("pass-again", "New, again", "new-password")}
      <div class="frow"><button class="btn" type="button" data-security="change">Save passphrase</button></div>
    </div>
    ${s.passphrase ? `<div class="panel">
      <b>When InSight opens</b>
      <p class="settings-hint">${s.ask ? "It asks for the passphrase."
        : "Opening it from its icon is enough on this computer."}</p>
      ${field("pass-ask", "Passphrase", "current-password")}
      <div class="frow"><button class="btn" type="button" data-security="ask">
        ${s.ask ? "Stop asking on this computer" : "Ask every time"}</button></div>
    </div>` : ""}
    <p class="settings-hint" id="security-msg" role="status"></p>`;
}

async function postSecurity(action){
  const v = id => (document.getElementById(id) || {}).value || "";
  const said = msg => { document.getElementById("security-msg").textContent = msg; };
  if (action === "change" && v("pass-new") !== v("pass-again")) return said("The two new ones differ.");
  const [url, body] = action === "change"
    ? ["/api/security/passphrase", {current: v("pass-current"), new: v("pass-new")}]
    : ["/api/security/ask", {ask: !STATE.security.ask, passphrase: v("pass-ask")}];
  try {
    const d = await (await fetch(url, {
      method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(body)})).json();
    if (!d.ok) return said(d.msg || "Could not save.");
    if (d.key) localStorage.setItem("insight-key", d.key);
    STATE.recovery = d.recovery || "";
    await loadSecurity();
    renderSettings();
    said(d.msg);
  } catch(e){ said("Could not save: " + e.message); }
}

async function lockNow(){
  await fetch("/api/lock", {method:"POST"});
  lockNews.postMessage("locked");
  signInPage();  // a fresh page: nothing shown before stays in it
}

function renderSettings(){
  const pane = document.getElementById("settings-pane");
  pane.innerHTML = STATE.settingsPage === "notify" ? notifyPage()
    : STATE.settingsPage === "startup" ? startupPage()
    : STATE.settingsPage === "storage" ? storagePage()
    : STATE.settingsPage === "ai" ? aiPage()
    : STATE.settingsPage === "sources" ? sourcesPage()
    : STATE.settingsPage === "security" ? securityPage()
    : themePage();
  document.querySelectorAll("#settings-nav button").forEach(b =>
    b.classList.toggle("active", b.dataset.page === STATE.settingsPage));
  if (STATE.settingsPage === "notify"){
    document.getElementById("notify-save").addEventListener("click", saveNotifySettings);
    document.getElementById("notify-test").addEventListener("click", sendNotifyTest);
  }
  if (STATE.settingsPage === "sources")
    document.getElementById("sec-save").addEventListener("click", saveSecContact);
}

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), ' +
  'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusablesIn(el){
  return [...el.querySelectorAll(FOCUSABLE)].filter(n => n.offsetParent !== null || n === el);
}

// A dialog that lets Tab wander onto the page behind it is a trap of a different
// kind: keyboard and screen-reader users end up operating a feed they cannot
// see while a modal covers it. Cycle within the card instead.
function trapFocus(e, modalId = "settings"){
  if (e.key !== "Tab") return;
  const card = document.querySelector(`#${modalId} .modal-card`);
  if (!card) return;
  const items = focusablesIn(card);
  if (!items.length) return;
  const first = items[0], last = items[items.length - 1];
  const active = document.activeElement;
  if (e.shiftKey && (active === first || !card.contains(active))){
    e.preventDefault(); last.focus();
  } else if (!e.shiftKey && active === last){
    e.preventDefault(); first.focus();
  }
}

function openSettings(page){
  STATE.settingsPage = page || STATE.settingsPage || "theme";
  // Remember where focus came from so closing returns it there rather than
  // dumping the caret at the top of the document.
  STATE.settingsOpener = document.activeElement;
  renderSettings();
  document.getElementById("settings").classList.remove("hidden");
  document.getElementById("settings-close").focus();
}

function closeSettings(){
  document.getElementById("settings").classList.add("hidden");
  const opener = STATE.settingsOpener;
  STATE.settingsOpener = null;
  STATE.recovery = "";
  if (opener && typeof opener.focus === "function") opener.focus();
  else document.getElementById("settings-open").focus();
  // The alarm list shows whether a delivery channel is on, so it may be stale
  // after a visit to the Notifications page.
  if (STATE.view === "alarms") render();
}

const settingsOpen = () =>
  !document.getElementById("settings").classList.contains("hidden");
