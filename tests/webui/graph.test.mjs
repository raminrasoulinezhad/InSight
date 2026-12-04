// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The Graph tab: insiders with a bell, and companies at least two of them traded.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();
const { linkGraph, graphSvg } = ctx;
const { personKey } = lex;

const co = (key, name) => {
  const [exchange, ticker] = key.split(":");
  return { key, issuer_name: name, exchange, ticker };
};

const person = (name, companies) => ({ insider_name: name, companies });

test("a company is drawn only when two followed insiders trade it", () => {
  const keys = new Set([personKey("Ada Lovelace"), personKey("Bea")]);
  const model = linkGraph(
    [
      person("Ada Lovelace", [co("TSE:AAA", "Alpha"), co("TSE:ZZZ", "Solo")]),
      person("Bea", [co("TSE:AAA", "Alpha"), co("TSE:BBB", "Beta")]),
      person("Cara", [co("TSE:AAA", "Alpha")]),
    ],
    keys,
  );
  assert.equal(model.followed, 2);
  assert.deepEqual(Array.from(model.companies.map((c) => c.key)), ["TSE:AAA"]);
  assert.deepEqual(Array.from(model.companies[0].people), ["Ada Lovelace", "Bea"]);
  assert.equal(model.solo, 2);
  assert.ok(model.people.every((p) => p.name !== "Cara"));
});

test("more shared insiders rank first, and a lone follower stays on the graph", () => {
  const keys = new Set([personKey("Ada"), personKey("Bea"), personKey("Cara")]);
  const model = linkGraph(
    [
      person("Ada", [co("TSE:AAA", "Alpha"), co("TSE:BBB", "Beta")]),
      person("Bea", [co("TSE:AAA", "Alpha")]),
      person("Cara", [co("TSE:CCC", "Only Cara")]),
    ],
    keys,
  );
  assert.deepEqual(Array.from(model.companies.map((c) => c.key)), ["TSE:AAA"]);
  assert.equal(model.companies[0].people.length, 2);
  assert.equal(model.people[0].name, "Ada");
  const cara = Array.from(model.people).find((p) => p.name === "Cara");
  assert.deepEqual(Array.from(cara.keys), []);
});

test("companies one pair shares sit together, and a higher count still ranks first", () => {
  const keys = new Set(["Ada", "Bea", "Cara", "Dan"].map(personKey));
  const model = linkGraph(
    [
      person("Ada", [co("TSE:ALP", "Alpha"), co("TSE:ZUL", "Zulu")]),
      person("Bea", [co("TSE:ALP", "Alpha"), co("TSE:ZUL", "Zulu")]),
      person("Cara", [co("TSE:MID", "Middle"), co("TSE:ZUL", "Zulu")]),
      person("Dan", [co("TSE:MID", "Middle")]),
    ],
    keys,
  );
  assert.deepEqual(
    Array.from(model.companies.map((c) => c.ticker)),
    ["ZUL", "ALP", "MID"],
  );
});

test("the drawing stops at the cap and says how many shared companies were left off", () => {
  const companies = [];
  for (let i = 0; i < 43; i++) {
    companies.push(co(`TSE:${String(i).padStart(3, "0")}`, `Name ${i}`));
  }
  const model = linkGraph(
    [person("Ada", companies), person("Bea", companies)],
    new Set([personKey("Ada"), personKey("Bea")]),
  );
  assert.equal(model.companies.length, 40);
  assert.equal(model.hidden, 3);
  assert.equal(model.companies[0].people.length, 2);
});

test("a company with no ticker is left out", () => {
  const blank = { key: ":", issuer_name: "", exchange: "", ticker: "" };
  const model = linkGraph(
    [person("Ada", [blank]), person("Bea", [blank])],
    new Set([personKey("Ada"), personKey("Bea")]),
  );
  assert.equal(model.companies.length, 0);
  assert.equal(model.solo, 0);
});

test("the svg names both sides and draws an edge per shared insider", () => {
  const model = linkGraph(
    [
      person("Ada Lovelace", [co("TSE:AAA", "Alpha Mine")]),
      person("Bea", [co("TSE:AAA", "Alpha Mine")]),
    ],
    new Set([personKey("Ada Lovelace"), personKey("Bea")]),
  );
  const svg = graphSvg(model);
  assert.match(svg, /data-person="Ada Lovelace"/);
  assert.match(svg, /data-ticker="AAA"/);
  assert.match(svg, /Alpha Mine/);
  assert.equal(svg.match(/class="gedge"/g).length, 2);
  assert.match(svg, />2</);
  assert.equal(graphSvg({ people: [], companies: [] }), "");
});
