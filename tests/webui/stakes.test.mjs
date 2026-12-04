// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Stake holders join the graph the same way a followed insider does.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();
const { graphPeople, linkGraph, graphSvg } = ctx;
const { personKey } = lex;

test("a followed holder shares a company with an insider, and an unfollowed one stays off", () => {
  const people = graphPeople(
    [
      {
        insider_name: "Eric Sprott",
        companies: [{ key: "TSE:AEM", issuer_name: "Agnico Eagle", exchange: "TSE", ticker: "AEM" }],
      },
    ],
    [
      {
        name: "Euro Pacific Asset Management, LLC",
        positions: [{ key: "TSE:AEM", issuer_name: "Agnico Eagle", exchange: "TSE", ticker: "AEM" }],
      },
      {
        name: "Quiet Capital",
        positions: [{ key: "TSE:AEM", issuer_name: "Agnico Eagle", exchange: "TSE", ticker: "AEM" }],
      },
    ],
  );
  const model = linkGraph(
    people,
    new Set([personKey("Eric Sprott"), personKey("Euro Pacific Asset Management, LLC")]),
  );
  assert.equal(model.followed, 2);
  assert.deepEqual(Array.from(model.companies.map((c) => c.key)), ["TSE:AEM"]);
  assert.equal(model.companies[0].people.length, 2);
  const svg = graphSvg(model);
  assert.match(svg, /data-kind="holder"/);
  assert.match(svg, /data-kind="insider"/);
  assert.doesNotMatch(svg, /Quiet Capital/);
});
