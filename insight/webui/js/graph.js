// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

const GRAPH_MONTHS = 24;
const GRAPH_CAP = 40;

function clipLabel(s, n){
  s = s || "";
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function linkGraph(insiders, alarmKeys){
  const people = [];
  const byKey = new Map();
  for (const p of insiders || []){
    if (!alarmKeys || !alarmKeys.has(personKey(p.insider_name))) continue;
    const keys = new Set();
    for (const c of p.companies || []){
      const key = (c.key || `${c.exchange || ""}:${c.ticker || ""}`).toUpperCase();
      if (!key || key === ":") continue;
      let row = byKey.get(key);
      if (!row){
        row = {
          key,
          issuer_name: c.issuer_name || key,
          exchange: (c.exchange || "").toUpperCase(),
          ticker: (c.ticker || "").toUpperCase(),
          people: [],
        };
        byKey.set(key, row);
      }
      if (!row.people.includes(p.insider_name)) row.people.push(p.insider_name);
      keys.add(key);
    }
    people.push({name: p.insider_name, keys, kind: p.kind || "insider"});
  }
  const shared = [];
  let solo = 0;
  for (const row of byKey.values()){
    if (row.people.length < 2){ solo++; continue; }
    shared.push(row);
  }
  shared.sort((a, b) => b.people.length - a.people.length
    || a.issuer_name.localeCompare(b.issuer_name));
  const hidden = Math.max(0, shared.length - GRAPH_CAP);
  const companies = shared.slice(0, GRAPH_CAP);
  const keep = new Set(companies.map(c => c.key));
  for (const p of people) p.keys = [...p.keys].filter(k => keep.has(k));
  // Count stays the top-to-bottom order, so a company more of your insiders
  // trade stays above one fewer of them share. Within a count, group a
  // person's companies together and sit that person beside them.
  const orderPeople = () => {
    const index = new Map(companies.map((c, i) => [c.key, i]));
    const center = p => p.keys.length
      ? p.keys.reduce((s, k) => s + index.get(k), 0) / p.keys.length
      : Number.POSITIVE_INFINITY;
    people.sort((a, b) => center(a) - center(b) || a.name.localeCompare(b.name));
  };
  const orderCompanies = () => {
    const at = new Map(people.map((p, i) => [p.name, i]));
    const score = c => c.people.reduce((s, n) => s + (at.get(n) ?? 0), 0) / c.people.length;
    companies.sort((a, b) => b.people.length - a.people.length
      || score(a) - score(b)
      || a.issuer_name.localeCompare(b.issuer_name));
  };
  orderPeople();
  orderCompanies();
  orderPeople();
  return {people, companies, solo, hidden, followed: people.length};
}

function graphSvg(model){
  const people = model.people || [];
  const companies = model.companies || [];
  if (!people.length || !companies.length) return "";
  const rowH = 40;
  const top = 16;
  const h = top + Math.max(people.length, companies.length) * rowH + 16;
  const w = 1040;
  const px = 280;
  const cx = 560;
  const yOf = i => top + i * rowH + rowH / 2;
  const at = new Map(people.map((p, i) => [p.name, i]));
  let edges = "";
  companies.forEach((c, ci) => {
    const y2 = yOf(ci);
    for (const name of c.people){
      const pi = at.get(name);
      if (pi == null) continue;
      const y1 = yOf(pi);
      const mx = (px + cx) / 2;
      edges += `<path class="gedge" data-person="${esc(name)}" data-key="${esc(c.key)}"
        d="M ${px} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${cx} ${y2}"/>`;
    }
  });
  const personNodes = people.map((p, i) => {
    const y = yOf(i);
    const alone = p.keys.length ? "" : " alone";
    return `<g class="gnode person${alone}" data-person="${esc(p.name)}" data-kind="${esc(p.kind || "insider")}" tabindex="0" role="button"
      aria-label="${esc(p.name)}">
      <title>${esc(nickOf(p.name) ? `${nickOf(p.name)} (${p.name})` : p.name)}</title>
      <text x="${px - 16}" y="${y}" text-anchor="end" dominant-baseline="middle" aria-hidden="true">${esc(clipLabel(nickOf(p.name) || p.name, 32))}</text>
      <circle cx="${px}" cy="${y}" r="6"/>
    </g>`;
  }).join("");
  const companyNodes = companies.map((c, i) => {
    const y = yOf(i);
    const n = c.people.length;
    const r = 5 + n * 3;
    const label = `${c.ticker}  ${clipLabel(c.issuer_name, 36)}`;
    return `<g class="gnode co" data-key="${esc(c.key)}" data-exch="${esc(c.exchange)}"
      data-ticker="${esc(c.ticker)}" data-name="${esc(c.issuer_name)}" tabindex="0" role="button"
      aria-label="${esc(c.issuer_name)}, ${n} insiders">
      <title>${esc(c.issuer_name)}</title>
      <circle cx="${cx}" cy="${y}" r="${r}"/>
      <text class="gcount" x="${cx + r + 10}" y="${y}" dominant-baseline="middle" aria-hidden="true">${n}</text>
      <text x="${cx + r + 28}" y="${y}" dominant-baseline="middle" aria-hidden="true">${esc(label)}</text>
    </g>`;
  }).join("");
  return `<svg class="graph-svg" viewBox="0 0 ${w} ${h}" role="img"
    aria-label="Insiders you follow and the companies they share">${edges}${personNodes}${companyNodes}</svg>`;
}

function stakeInsiders(holders){
  return (holders || []).map(h => ({
    insider_name: h.name,
    kind: "holder",
    companies: (h.positions || []).map(p => ({
      key: p.key,
      issuer_name: p.issuer_name,
      exchange: p.exchange || "",
      ticker: p.ticker || "",
    })),
  }));
}

function graphPeople(insiders, holders){
  const by = new Map();
  for (const p of insiders || []){
    by.set(personKey(p.insider_name), {...p, kind: "insider"});
  }
  for (const h of stakeInsiders(holders)){
    const key = personKey(h.insider_name);
    const prev = by.get(key);
    if (!prev){ by.set(key, h); continue; }
    prev.companies = (prev.companies || []).concat(h.companies || []);
  }
  return [...by.values()];
}

function renderGraph(){
  const d = STATE.graph;
  if (!d) return;
  const holders = (STATE.stakes && STATE.stakes.holders) || [];
  const model = linkGraph(graphPeople(d.insiders, holders), STATE.alarmKeys);
  const strongest = model.companies.length ? model.companies[0].people.length : 0;
  setStats(model.followed, "names you follow",
           model.companies.length, "companies they share",
           strongest || "–", "on the strongest");
  document.getElementById("datameta").textContent = `last ${GRAPH_MONTHS / 12} years`;
  let note = "A company is drawn when at least two names you follow meet on it. A meeting is a trade in the last two years, or a quarter-end holding on the Stakes tab. The number is how many of them. Click a name to open it.";
  if (model.solo) note += ` ${model.solo} ${model.solo === 1 ? "company" : "companies"} tied to only one of them stay off the graph.`;
  if (model.hidden) note += ` ${model.hidden} more shared companies sit below the top ${GRAPH_CAP}.`;
  const alone = model.people.filter(p => !p.keys.length).length;
  if (alone) note += ` ${alone} ${alone === 1 ? "insider shares" : "insiders share"} no company with the others here.`;
  document.getElementById("foot").textContent = note;
  const feedEl = document.getElementById("feed");
  if (!model.followed){
    feedEl.innerHTML = `<div class="nodata">Set a bell on an insider or a stake holder to see how the names you follow connect. The graph uses those alarms.</div>`;
    return;
  }
  if (!model.companies.length){
    feedEl.innerHTML = `<div class="nodata">None of the insiders you follow trade the same company in the last ${GRAPH_MONTHS / 12} years.</div>`;
    return;
  }
  feedEl.innerHTML = `<div class="graph-wrap">${graphSvg(model)}</div>`;
  bindGraphHover();
}

function bindGraphHover(){
  const svg = document.querySelector(".graph-svg");
  if (!svg) return;
  const clear = () => svg.querySelectorAll(".on").forEach(el => el.classList.remove("on"));
  const show = (person, key) => {
    clear();
    svg.querySelectorAll(".gedge").forEach(edge => {
      const hit = person ? edge.dataset.person === person : edge.dataset.key === key;
      if (!hit) return;
      edge.classList.add("on");
      const sel = person
        ? `.gnode.co[data-key="${CSS.escape(edge.dataset.key)}"]`
        : `.gnode.person[data-person="${CSS.escape(edge.dataset.person)}"]`;
      const other = svg.querySelector(sel);
      if (other) other.classList.add("on");
    });
    const self = person
      ? svg.querySelector(`.gnode.person[data-person="${CSS.escape(person)}"]`)
      : svg.querySelector(`.gnode.co[data-key="${CSS.escape(key)}"]`);
    if (self) self.classList.add("on");
  };
  svg.querySelectorAll(".gnode").forEach(node => {
    const enter = () => show(node.dataset.person || "", node.dataset.key || "");
    node.addEventListener("mouseenter", enter);
    node.addEventListener("focus", enter);
    node.addEventListener("mouseleave", clear);
    node.addEventListener("blur", clear);
  });
}

function openGraphNode(node){
  if (!node) return;
  // The graph is the last two years. Opening a name on the two-week window
  // would often land on an empty page, since that is not the window drawn.
  STATE.range = String(GRAPH_MONTHS);
  if (node.dataset.person){
    if (node.dataset.kind === "holder") goToHolder(node.dataset.person);
    else goToPerson(node.dataset.person);
  } else if (node.dataset.ticker) goToCompany(node.dataset.exch, node.dataset.ticker, node.dataset.name);
}

VIEWS.graph = {
  what: "the graph",
  async load(){
    [STATE.graph, STATE.stakes] = await Promise.all([
      getJson("/api/insiders?months=" + GRAPH_MONTHS),
      getJson("/api/stakes"),
    ]);
  },
  render: renderGraph,
};
