// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The facts beside a company on an interview card: the moment in the video,
// the guest's own holding, and whether the name is a guess.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ivExtras, ivClock } = loadUi().ctx;

test("a company links to the moment it comes up", () => {
  const html = ivExtras({ t: 750, at: "https://www.youtube.com/watch?v=abcdefghijk&t=750s" });
  assert.match(html, /href="https:\/\/www\.youtube\.com\/watch\?v=abcdefghijk&amp;t=750s"/);
  assert.match(html, /▶ 12:30/);
});

test("an hour-long video shows hours", () => {
  assert.equal(ivClock(3725), "1:02:05");
});

test("an unsure name says so, with the clue", () => {
  assert.match(ivExtras({ name_confidence: "low", clue: "Zgounder mine" }), /name unsure: Zgounder mine/);
});

test("a lookup's verdict replaces the unsure flag", () => {
  const html = ivExtras({ name_confidence: "low", checked: "looked up" });
  assert.match(html, /name looked up/);
  assert.doesNotMatch(html, /unsure/);
});

test("the guest's holding is shown, and nothing is shown when none is known", () => {
  assert.match(ivExtras({ position: "owns" }), /guest owns it/);
  assert.equal(ivExtras({}), "");
});

test("each engine is labelled, with the model only where one applies", () => {
  const { engineLabel, cardEngine } = loadUi().ctx;
  assert.equal(engineLabel("free", "opus"), "Free models");
  assert.equal(engineLabel("claude_agent", "opus"), "Claude Code agent · opus");
  assert.equal(engineLabel("gpt", ""), "");
  assert.equal(cardEngine({ route: "claude-code", model: "sonnet" }), "Claude Code · sonnet");
  assert.equal(cardEngine({ route: "openrouter", model: "nvidia/nemotron" }), "nvidia/nemotron");
});

test("an engine that cannot run here says what fixes it", () => {
  const { engineHint } = loadUi().ctx;
  const engines = { claude: { ok: false, why: "Claude Code is not installed on this computer." } };
  assert.match(engineHint("claude", engines), /not installed/);
  assert.equal(engineHint("free", engines), "");
  assert.equal(engineHint("claude", undefined), "");
});

test("a card's video link is rebuilt from the id, never the pasted text", () => {
  const { watchUrl } = loadUi().ctx;
  assert.equal(watchUrl("abcdefghijk"), "https://www.youtube.com/watch?v=abcdefghijk");
  assert.ok(watchUrl("javascript:alert(1)").startsWith("https://www.youtube.com/watch?v="));
});
