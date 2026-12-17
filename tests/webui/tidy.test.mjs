// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Repeated points in a company note, and the tidy dialog's diff.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();
const { noteRepeats, renderTidy, renderNote } = ctx;
const { STATE } = lex;

const plain = (r) => JSON.parse(JSON.stringify(r));

test("an exact repeat is suggested for removal, keeping the first", () => {
  const text = "• Drilling starts in March at Red Lake\n• Other point\n• Drilling starts in March at Red Lake";
  assert.deepEqual(plain(noteRepeats(text)), [{ drop: 2, keep: 0, exact: true }]);
});

test("the same point from two interviews matches despite the speaker tags", () => {
  const text =
    "• [Jane Doe - Mar 2026] Cash covers two years of exploration spending\n" +
    "• [John Roe - Jun 2026] Cash covers two years of exploration spending";
  assert.deepEqual(plain(noteRepeats(text)), [{ drop: 1, keep: 0, exact: true }]);
});

test("of a near repeat, the bullet that says less goes", () => {
  const text =
    "• Management bought shares after the drill results came out\n" +
    "• Management bought shares after the drill results came out, about $2M worth";
  assert.deepEqual(plain(noteRepeats(text)), [{ drop: 0, keep: 1, exact: false }]);
});

test("different numbers or a different key word are not a repeat", () => {
  assert.deepEqual(plain(noteRepeats("• has cash of $50M\n• has debt of $50M")), []);
  assert.deepEqual(
    plain(noteRepeats("• Resource grew to 2.1 million ounces gold\n• Resource grew to 3.4 million ounces gold")),
    [],
  );
});

test("short bullets count only when repeated word for word", () => {
  assert.deepEqual(plain(noteRepeats("• Drill results due in May\n• drill results due in May.")), [
    { drop: 1, keep: 0, exact: true },
  ]);
  assert.deepEqual(plain(noteRepeats("• Drill results due in May\n• Drill results due in June")), []);
});

test("three copies give two suggestions, all pointing at one kept line", () => {
  const b = "• Permit decision expected before year end";
  assert.deepEqual(plain(noteRepeats([b, b, b].join("\n"))), [
    { drop: 1, keep: 0, exact: true },
    { drop: 2, keep: 0, exact: true },
  ]);
});

test("the diff marks only the repeats, ticked only once picked", () => {
  const text = "• Permit decision expected before year end\n• Other\n• Permit decision expected before year end";
  const html = renderTidy(text, new Set());
  assert.equal((html.match(/class="tidy-pick"/g) || []).length, 1);
  assert.match(html, /the same as line 1/);
  assert.doesNotMatch(html, /checked/);
  assert.match(renderTidy(text, new Set([2])), /data-i="2" checked/);
});

test("the diff escapes note text", () => {
  const b = "• <img src=x onerror=alert(1)> insider bought shares again";
  assert.doesNotMatch(renderTidy(`${b}\n${b}`, new Set()), /<img/);
});

test("the note bar offers tidying only when something repeats", () => {
  const c = { exchange: "TSX", ticker: "ABC", issuer_name: "Abc Corp" };
  STATE.notes["TSX:ABC"] = "• Drilling starts in March at Red Lake\n• Drilling starts in March at Red Lake";
  assert.match(renderNote(c), /note-tidy[\s\S]*1 repeated point/);
  STATE.notes["TSX:ABC"] = "• Drilling starts in March at Red Lake";
  assert.doesNotMatch(renderNote(c), /note-tidy/);
  delete STATE.notes["TSX:ABC"];
});

test("a summary shows the old note as − lines and the suggestion as ticked + lines", () => {
  const html = ctx.renderSummary("• one\n• two",
    [{ text: "kept", warn: [] }, { text: "made up 9", warn: ["number 9 is not in the note"] }],
    new Set([0]));
  assert.equal((html.match(/tidy-row drop/g) || []).length, 2);
  assert.equal((html.match(/tidy-row add/g) || []).length, 2);
  assert.match(html, /data-i="0" checked/);
  assert.doesNotMatch(html, /data-i="1" checked/);
  assert.match(html, /⚠ number 9 is not in the note/);
});

test("a note of 8 bullets offers a summary, one of 7 does not", () => {
  const c = { exchange: "TSX", ticker: "ABC", issuer_name: "Abc Corp" };
  const note = n => Array.from({ length: n }, (_, i) => `• distinct point number ${i}`).join("\n");
  STATE.notes["TSX:ABC"] = note(8);
  assert.match(renderNote(c), /note-sum/);
  STATE.notes["TSX:ABC"] = note(7);
  assert.doesNotMatch(renderNote(c), /note-sum/);
  delete STATE.notes["TSX:ABC"];
});

test("the token panel lists each user of tokens and their total", () => {
  const html = ctx.tokensPanel({
    "claude-code (sonnet)": { in: 1500, out: 200, calls: 2, since: "2026-12-16" },
    groq: { in: 500, out: 100, calls: 1, since: "2026-12-10" },
  });
  assert.match(html, /since 2026-12-10/);
  assert.match(html, /<td>groq<\/td>/);
  assert.match(html, /<th>Total<\/th><th>2,000<\/th><th>300<\/th><th>3<\/th>/);
  assert.match(ctx.tokensPanel({}), /No AI calls yet/);
});

test("an interview's new bullets list under the note, repeats flagged and unticked", () => {
  const html = ctx.renderIncoming("• Drilling starts in March at Red Lake",
    ["[Rick Rule - Mar 2026] Drilling starts in March at Red Lake", "[Rick Rule - Mar 2026] Cheap"],
    new Set([1]));
  assert.equal((html.match(/tidy-row add/g) || []).length, 2);
  assert.match(html, /repeats line 1/);
  assert.doesNotMatch(html, /data-i="0" checked/);
  assert.match(html, /data-i="1" checked/);
});

test("a later new bullet that repeats an earlier new one is caught too", () => {
  const m = ctx.repeatsEarlier(["• a note", "• Permit decision expected before year end",
    "• Permit decision expected before year end"], 1);
  assert.equal(JSON.stringify([...m]), "[[2,1]]");
});

test("a followed company in an interview links to the watchlist's listing of it", () => {
  STATE.data = { companies: [{ issuer_name: "ABC Corp", exchange: "TSXV", ticker: "ABC" }] };
  const html = ctx.ivCompanyLink({ name: "ABC Corp", exchange: "TSX", ticker: "ABC" });
  assert.match(html, /class="xnav" data-exch="TSXV" data-ticker="ABC"/);
  assert.match(html, /TSXV:ABC/);
  STATE.data = null;
});
