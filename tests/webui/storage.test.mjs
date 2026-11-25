// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The Storage settings page: where records live, and the control that moves them.

import { strict as assert } from "node:assert";
import test from "node:test";

import { loadUi } from "./harness.mjs";

const { ctx, lex } = loadUi();

test("the storage page names the folder in use and the move", () => {
  lex.STATE.storage = {
    path: null,
    current: "/data/InSight",
    default: "/data/InSight",
    backups: "/data/InSight-backups",
    pending: false,
    local: ["chrome-profile", "sedi-profile"],
  };
  const html = ctx.storagePage();
  assert.match(html, /\/data\/InSight/);
  assert.match(html, /\/data\/InSight-backups/);
  assert.match(html, /id="storage-move"/);
  assert.match(html, /id="storage-local"/);
  assert.match(html, /chrome-profile/);
  assert.match(html, /email password/);
  assert.match(html, /AI keys stay on this computer/);
});

test("a chosen folder and an unfinished move are both visible", () => {
  lex.STATE.storage = {
    path: "/sync/InSight",
    default: "/data/InSight",
    backups: "/data/InSight-backups",
    pending: true,
    local: ["sedi-profile"],
  };
  const html = ctx.storagePage();
  assert.match(html, /\/sync\/InSight/);
  assert.match(html, /did not finish/);
  assert.match(html, /value="\/sync\/InSight"/);
});
