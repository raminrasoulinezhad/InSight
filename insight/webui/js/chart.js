// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

const CHART_MARKETS = [
  {symbol:"TVC:GOLD", label:"Gold"},
  {symbol:"TVC:SILVER", label:"Silver"},
  {symbol:"TVC:PLATINUM", label:"Platinum"},
  {symbol:"TVC:USOIL", label:"Oil"},
];
// Our watchlist uses MarketBeat's codes. The chart wants TradingView's.
const TV_EXCHANGE = { TSE:"TSX", TSX:"TSX", NYSEAMERICAN:"AMEX", AMEX:"AMEX" };

function tvExchange(exch){
  const e = String(exch || "").toUpperCase();
  return TV_EXCHANGE[e] || e;
}

function tvSymbol(exch, ticker){
  const t = String(ticker || "").trim().toUpperCase();
  const x = tvExchange(exch);
  if (!x || !t) return "";
  return x + ":" + t;
}

function chartEntries(companies){
  const rows = [];
  const seen = new Set();
  for (const m of CHART_MARKETS){
    seen.add(m.symbol);
    rows.push({symbol:m.symbol, label:m.label, ticker:"", group:"market"});
  }
  const cos = (companies || []).slice().sort((a, b) =>
    String(a.issuer_name || a.name || "").localeCompare(String(b.issuer_name || b.name || "")));
  for (const c of cos){
    const symbol = tvSymbol(c.exchange, c.ticker);
    if (!symbol || seen.has(symbol)) continue;
    seen.add(symbol);
    rows.push({
      symbol,
      label: c.issuer_name || c.name || symbol,
      ticker: String(c.ticker || "").toUpperCase(),
      group: "company",
    });
  }
  return rows;
}

function chartWidgetUrl(symbol, mode, symbols){
  const sym = symbol || "TVC:GOLD";
  const list = (symbols && symbols.length ? symbols : [sym]).join("\u001f");
  const theme = mode === "light" ? "light" : "dark";
  const pairs = [
    ["frameElementId", "insightchart"],
    ["symbol", sym],
    ["interval", "D"],
    ["hidesidetoolbar", "0"],
    ["symboledit", "1"],
    ["saveimage", "1"],
    ["withdateranges", "1"],
    ["hideideas", "1"],
    ["details", "1"],
    ["style", "1"],
    ["theme", theme],
    ["timezone", "America/Toronto"],
    ["locale", "en"],
    ["watchlist", list],
  ];
  return "https://s.tradingview.com/widgetembed/?" +
    pairs.map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
}

function chartRowsHtml(entries, active, q){
  const want = (q || "").trim().toLowerCase();
  const shown = entries.filter(e => !want ||
    (e.label + " " + e.symbol + " " + (e.ticker || "")).toLowerCase().includes(want));
  if (!shown.length) return `<p class="chart-empty">Nothing matches.</p>`;
  let html = "", group = "";
  for (const e of shown){
    if (e.group !== group){
      group = e.group;
      html += `<div class="chart-group">${group === "market" ? "Markets" : "Watchlist"}</div>`;
    }
    html += `<button type="button" class="chart-row${e.symbol === active ? " active" : ""}"
      data-symbol="${esc(e.symbol)}">
      <span class="chart-name">${esc(e.label)}</span>
      <span class="chart-sym">${esc(e.symbol)}</span>
    </button>`;
  }
  return html;
}

function paintChartRows(){
  const host = document.querySelector(".chart-rows");
  if (!host) return;
  host.innerHTML = chartRowsHtml(STATE.chartEntries || [], STATE.chartSymbol, STATE.chartQ);
}

function syncChartFrame(){
  const frame = document.getElementById("chart-frame");
  if (!frame) return;
  frame.src = chartWidgetUrl(
    STATE.chartSymbol || "TVC:GOLD", themeMode(STATE.theme), STATE.chartSymbols || []);
}

// A holding can be one TradingView does not have. The page cannot see into its
// frame, so the other address is always offered beside it.
const chartElsewhere = () => STATE.chartElse && STATE.chartElse.symbol === STATE.chartSymbol
  ? `No chart here? <a href="${extLink(STATE.chartElse.url)}" target="_blank" rel="noopener noreferrer">See it on stockanalysis.com</a>` : "";

function selectChartSymbol(symbol){
  if (!symbol || symbol === STATE.chartSymbol) return;
  STATE.chartSymbol = symbol;
  document.getElementById("chart-else").innerHTML = chartElsewhere();
  syncChartFrame();
  document.querySelectorAll(".chart-row").forEach(b =>
    b.classList.toggle("active", b.dataset.symbol === symbol));
}

function renderChart(){
  const companies = (STATE.data && STATE.data.companies) || [];
  const entries = chartEntries(companies);
  STATE.chartEntries = entries;
  STATE.chartSymbols = entries.map(e => e.symbol);
  if (!STATE.chartSymbol) STATE.chartSymbol = "TVC:GOLD";
  setStats("", "", "", "", "", "");
  document.getElementById("datameta").textContent = "prices from TradingView";
  document.getElementById("foot").textContent =
    "Chart by TradingView. Prices are theirs, not part of the insider record.";
  document.getElementById("feed").innerHTML = `
    <div class="chart-wrap">
      <aside class="chart-list">
        <input type="search" id="chart-q" placeholder="Find a name or ticker…"
          value="${esc(STATE.chartQ || "")}" aria-label="Filter the chart list" />
        <div class="chart-rows">${chartRowsHtml(entries, STATE.chartSymbol, STATE.chartQ)}</div>
      </aside>
      <div class="chart-pane">
        <iframe id="chart-frame" title="Price chart"
          sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox"
          src="${esc(chartWidgetUrl(STATE.chartSymbol, themeMode(STATE.theme), STATE.chartSymbols))}"></iframe>
        <a class="chart-credit" href="https://www.tradingview.com/" target="_blank" rel="noopener">Chart by TradingView</a>
        <span class="chart-credit" id="chart-else">${chartElsewhere()}</span>
      </div>
    </div>`;
  const box = document.getElementById("chart-q");
  if (box) box.addEventListener("input", () => {
    STATE.chartQ = box.value;
    paintChartRows();
  });
}

function goToChart(exch, ticker){ openChart(tvSymbol(exch, ticker)); }

function openChart(symbol, elsewhere){
  pushNav("jump");
  STATE.view = "chart";
  // A leftover filter would hide the company you just asked to see.
  STATE.chartQ = "";
  if (symbol) STATE.chartSymbol = symbol;
  STATE.chartElse = elsewhere ? {symbol, url: elsewhere} : null;
  syncControls();
  load();
}

VIEWS.chart = {
  what: "the watchlist",
  async load(){
    // The company list is the whole watchlist at any range, so a chart open
    // reuses whatever the Companies tab already loaded.
    if (STATE.data) return;
    const d = await getJson("/api/data?days=14");
    indexCompanies(d); STATE.data = d;
  },
  render: renderChart,
};
