// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Insider nicknames: shown beside the filed name, and found by search.

import { strict as assert } from "node:assert";
import test, { beforeEach } from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();
const { indexInsiders, renderPerson } = ctx;
const { nickOf, nameHtml, STATE } = lex;

// Set per test: the page's own startup load replaces STATE.nicknames once it settles.
beforeEach(async () => {
  await new Promise(setImmediate);
  STATE.nicknames = { "2176423 ONTARIO LTD": "Eric Sprott" };
});

test("a nickname is found whatever the case or spacing of the filed name", () => {
  assert.equal(nickOf("2176423  Ontario Ltd "), "Eric Sprott");
  assert.equal(nickOf("Someone Else"), "");
});

test("the nickname leads and the filed name stays visible", () => {
  assert.equal(nameHtml("2176423 Ontario Ltd"),
    'Eric Sprott <span class="aka">(2176423 Ontario Ltd)</span>');
  assert.equal(nameHtml("<b>x</b>"), "&lt;b&gt;x&lt;/b&gt;");
});

test("searching by the nickname finds the insider", () => {
  const p = { insider_name: "2176423 Ontario Ltd", roles: [], companies: [] };
  indexInsiders({ insiders: [p] });
  assert.ok(p._hay.includes("eric sprott"));
});

test("the insider card offers to set the nickname under the filed name", () => {
  const p = { insider_name: "2176423 Ontario Ltd", roles: [], companies: [], company_count: 0,
    txn_count: 0, net_value: 0 };
  indexInsiders({ insiders: [p] });
  const html = renderPerson(p);
  assert.match(html, /data-nick="2176423 Ontario Ltd"/);
  assert.match(html, /Eric Sprott <span class="aka">/);
});
