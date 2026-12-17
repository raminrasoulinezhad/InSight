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
