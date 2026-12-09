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
