// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// A launch that meets an older InSight still running opens it with ?updated=1.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

test("an older server's page says to restart, and drops the mark from the address", () => {
  const { ctx, el } = loadUi();
  let address = "";
  ctx.history.replaceState = (_state, _title, url) => { address = url; };
  ctx.showUpdated("?updated=1");
  assert.match(el("updated").textContent, /InSight was updated\. Restart to finish/);
  assert.equal(address, "/");
});

test("an ordinary launch says nothing", () => {
  const { ctx, el } = loadUi();
  ctx.showUpdated("");
  assert.equal(el("updated").textContent, "");
});
