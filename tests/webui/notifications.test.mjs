// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The Notifications tab: fetches grouped by day, and a total that does not
// match shares x price flagged for checking.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx } = loadUi();
const { notifDays, totalMismatch } = ctx;

test("fetches on the same day share one heading, newest day first", () => {
  const days = notifDays([
    { start: "2026-12-08T15:00:00", entries: [] },
    { start: "2026-12-08T09:00:00", entries: [] },
    { start: "2026-12-07T09:00:00", entries: [] },
  ]);
  assert.deepEqual(Array.from(days, (d) => d.runs.length), [2, 1]);
});

test("a total that is not shares x price is flagged", () => {
  assert.equal(totalMismatch({ shares: 100, avg_price: 2, total_value: 200 }), false);
  assert.equal(totalMismatch({ shares: 100, avg_price: 2, total_value: 2000 }), true);
  assert.equal(totalMismatch({ shares: 100, avg_price: null, total_value: 2000 }), false);
});

test("money columns name the currency, and only a flagged trade gets a check line", () => {
  const { notifTrades } = loadUi().ctx;
  const clean = { transaction_date: "2026-12-01", insider_name: "A", transaction_type: "Buy",
    shares: 100, avg_price: 2, total_value: 200, usual_price: 2.1, currency: "CAD" };
  const html = notifTrades([clean]);
  assert.match(html, /200 CAD/);
  assert.match(html, /2\.1 CAD/);
  assert.doesNotMatch(html, /Check|>ok</);
  assert.match(notifTrades([{ ...clean, total_value: 999 }]), /⚠ total ≠ shares × price/);
});

test("an alert's company and insider names open them, with the ticker beside the company", () => {
  const { ctx } = loadUi();
  const t = { transaction_date: "2026-12-11", issuer_name: "Tamarack Valley Energy Ltd.",
    exchange: "TSE", ticker: "TVE", insider_name: "Jason Jaskela", transaction_type: "Buy",
    shares: 10, avg_price: 1, total_value: 10, currency: "CAD" };
  const row = ctx.notifTrades([t]);
  assert.match(row, /data-exch="TSE" data-ticker="TVE"/);
  assert.match(row, /<span class="ticker">TSE:TVE<\/span>/);
  assert.match(row, /data-person="Jason Jaskela"/);
  const co = ctx.notifHead({ alarm_key: "company:TSE:TVE", label: "Tamarack Valley Energy Ltd.", trades: [t] });
  assert.match(co, /class="xnav" data-exch="TSE" data-ticker="TVE"[\s\S]*TSE:TVE/);
  const who = ctx.notifHead({ alarm_key: "person:jason jaskela", label: "Jason Jaskela", trades: [t] });
  assert.match(who, /data-person="Jason Jaskela"/);
  assert.equal(ctx.notifHead({ kind: "test", label: "Test <x>" }), "Test &lt;x&gt;");
});
