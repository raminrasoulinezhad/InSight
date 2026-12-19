// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The Portfolio tab's drawing. Invented holdings only.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi, themeBlocks } from "./harness.mjs";

const { ctx } = loadUi();
const { pfRow, pfTable, pfPie, pfDonut, pfPeople, pfFreshness, pfJob, pfChartSymbol, pfColour } = ctx;

const holding = (over = {}) => ({
  rank: 1, symbol: "ABC", listings: ["ABC"], name: "Example Corp",
  sector: { name: "Energy", text: "Energy" }, asset_class: "Equity", quantity: "10",
  value: { amount: "1200.00", text: "$1,200.00 CAD" },
  allocation: { fraction: "0.5000", text: "50.0%" }, high_52w_gap: "—", price: "$120.00 CAD",
  avg_cost: { text: "$100.00 CAD", partial: false }, gain: "+20.0%",
  accounts: [{ bucket: "TFSA", fraction: "0.6000" }, { bucket: "RRSP", fraction: "0.4000" }],
  tax_fit: { text: "Growth", detail: ["One", "Two"] },
  chart_url: "https://stockanalysis.com/chart/TSX:ABC/", ...over,
});

test("a row has a cell for each of the 13 columns", () => {
  const row = pfRow(holding());
  assert.equal((row.match(/<td /g) || []).length, 13);
  const table = pfTable([holding()], "value", true);
  assert.equal((table.match(/<th /g) || []).length, 13);
  assert.equal((table.match(/aria-sort="descending"/g) || []).length, 1);
});

test("what private mode leaves out is drawn as hidden, not as nothing", () => {
  const row = pfRow(holding({ quantity: null, value: null, price: null, avg_cost: null }));
  assert.equal((row.match(/•••/g) || []).length, 4);
  assert.doesNotMatch(row, /null|undefined/);
});

test("cash, an unknown cost and a partial one keep their marks", () => {
  const cash = pfRow(holding({ symbol: "CASH:CAD", listings: ["CASH:CAD"], name: "", gain: null, chart_url: null }));
  assert.match(cash, /<b>CASH:CAD<\/b>/);
  assert.doesNotMatch(cash, /data-chart|pf-gain/);
  assert.match(pfRow(holding({ avg_cost: { text: "—", partial: false }, gain: null })), /c-cost t-num">—/);
  assert.match(pfRow(holding({ avg_cost: { text: "$9.00 CAD *", partial: true } })), /title="Some of it has no cost[^>]*>\$9\.00 CAD \*/);
  assert.match(pfRow(holding({ sector: { name: "Information Technology", text: "Info Tech" } })), /title="Information Technology">Info Tech/);
  assert.match(pfTable([], "value", true), /title="How far the price is below[^>]*><button data-sort="gap"/);
});

test("a loss keeps its sign and says so without colour", () => {
  assert.match(pfRow(holding({ gain: "-3.1%" })), /pf-gain down"[^>]*>-3\.1%/);
  assert.match(pfRow(holding()), /pf-gain up"[^>]*>\+20\.0%/);
});

test("a merged listing is named, and the account pie has words", () => {
  const row = pfRow(holding({ listings: ["ABC", "ABCU"] }));
  assert.match(row, /ABCU/);
  assert.match(row, /aria-label="TFSA 60%, RRSP 40%"/);
});

test("names from a broker cannot become markup", () => {
  const bad = `"'><img src=x onerror=1>`;
  const row = pfRow(holding({
    symbol: bad, listings: [bad, bad + "2"], name: bad, asset_class: bad, sector: { name: bad, text: bad },
    quantity: bad, price: bad, gain: bad, high_52w_gap: bad, tax_fit: { text: bad, detail: [bad] },
    accounts: [{ bucket: bad, fraction: "1" }],
  }));
  const people = pfPeople([{ id: bad, name: bad, accounts: [{ id: bad, label: bad }] }], null);
  const donut = pfDonut(0, bad, [bad], [{ label: bad, fraction: "1", detail: bad }]);
  for (const html of [row, people, donut, pfJob({ running: true, label: bad }), pfJob({ error: bad })])
    assert.doesNotMatch(html, /<img/);
});

test("the chart address becomes a TradingView symbol, and nothing else does", () => {
  assert.equal(pfChartSymbol("https://stockanalysis.com/chart/TSX:ABC/"), "TSX:ABC");
  assert.equal(pfChartSymbol("https://stockanalysis.com/chart/ABC/"), "ABC");
  assert.equal(pfChartSymbol("https://example.com/chart/ABC/"), "");
  assert.equal(pfChartSymbol(null), "");
  assert.equal(pfChartSymbol("https://stockanalysis.com/chart/TSX:A%/"), "", "not an address");
});

test("donut parts start where the one before ended, with a gap between", () => {
  // Dash and space make one turn (100): with more, a part that crosses the circle's
  // own start would stop there.
  const svg = pfPie([{ fraction: ".25", colour: "a" }, { fraction: ".75", colour: "b" }], "x", true);
  assert.match(svg, /stroke-dasharray="24\.40 75\.60" stroke-dashoffset="25\.00"/);
  assert.match(svg, /stroke-dasharray="74\.40 25\.60" stroke-dashoffset="0\.00"/);
  assert.match(pfPie([{ fraction: "1", colour: "a" }], "x", true), /stroke-dasharray="100\.00 0\.00"/);
});

test("an account group has one colour everywhere, and colours never repeat", () => {
  assert.equal(pfColour("Accounts", "RRSP", 0), pfColour("Accounts", "RRSP", 3));
  const first = Array.from({ length: 8 }, (_, i) => pfColour("Holdings", "x", i));
  assert.equal(new Set(first).size, 8);
  assert.equal(pfColour("Holdings", "x", 8), "var(--muted)");
  assert.equal(pfColour("Holdings", "Others", 2), "var(--muted)");
});

test("every theme has eight different chart colours that show on its panel", () => {
  const lum = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    .reduce((t, c, i) => t + c * [0.2126, 0.7152, 0.0722][i], 0);
  for (const [id, v] of Object.entries(themeBlocks())) {
    const pie = Array.from({ length: 8 }, (_, i) => v[`--pie-${i + 1}`]);
    assert.equal(new Set(pie).size, 8, id);
    for (const c of pie) {
      const [a, b] = [lum(c), lum(v["--panel"])].sort((x, y) => y - x);
      // The names and percentages beside the chart carry the rest.
      assert.ok((a + 0.05) / (b + 0.05) >= 1.75, `${id} ${c}`);
    }
  }
});

test("a person is ticked, half ticked or not, by their accounts", () => {
  const people = [{ id: "p", name: "Pat", accounts: [{ id: "a", label: "TFSA" }, { id: "b", label: "RRSP" }] }];
  assert.match(pfPeople(people, null), /data-person="p" checked/);
  assert.match(pfPeople(people, new Set(["a"])), /data-person="p" data-some="1">/);
  assert.match(pfPeople(people, new Set()), /data-person="p">/);
});

test("the page says how old the balances are and when a rate is a guess", () => {
  const f = { as_of: "2026-01-02T15:00:00+00:00", saved: true, demo: false, usd_cad: "1.36", guessed_rate: true };
  assert.match(pfFreshness(f), /Cached data from .*2026.*1 USD = 1\.36 CAD \(estimate\)/);
  assert.doesNotMatch(pfFreshness({ ...f, guessed_rate: false, saved: false }), /estimate|Cached/);
  assert.match(pfFreshness({ ...f, demo: true }), /invented example/);
  assert.match(pfFreshness({ ...f, behind: ["<i>'s Questrade is from Monday"] }), /&lt;i&gt;.*from Monday/);
  assert.match(pfFreshness({ ...f, as_of: null }), /No balances yet/);
});
