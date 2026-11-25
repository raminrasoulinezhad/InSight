// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The AI settings page: each provider can be turned on, and a key is typed, never echoed.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();

const SECRET = "saved-openrouter-key";

test("a provider row shows the switch, the model, and only the end of the key", () => {
  lex.STATE.ai = {
    providers: [
      {
        id: "openrouter",
        label: "OpenRouter",
        blurb: "Free models only.",
        model: "openrouter/free",
        enabled: true,
        configured: true,
        source: "settings",
        hint: "-key",
      },
      {
        id: "groq",
        label: "Groq",
        blurb: "Groq's free tier.",
        model: "groq/compound",
        enabled: false,
        configured: true,
        source: "env",
        hint: "cret",
      },
    ],
  };
  const html = ctx.aiPage();
  assert.match(html, /OpenRouter/);
  assert.match(html, /openrouter\/free/);
  assert.match(html, /data-ai="openrouter"[^>]*checked/);
  assert.match(html, /ending -key/);
  assert.match(html, /data-ai-save="openrouter"/);
  assert.match(html, /data-ai-clear="openrouter"/);
  assert.match(html, /data-ai="groq"/);
  assert.doesNotMatch(html, /data-ai="groq"[^>]*checked/);
  assert.doesNotMatch(html, /data-ai-clear="groq"/);
  assert.ok(!html.includes(SECRET));
  assert.match(html, /type="password"/);
  assert.doesNotMatch(html, /value="[^"]*key/);
});

test("the page says so when the settings could not be read", () => {
  lex.STATE.ai = null;
  assert.match(ctx.aiPage(), /Loading/);
  lex.STATE.ai = { error: true };
  assert.match(ctx.aiPage(), /Could not read the AI settings/);
});
