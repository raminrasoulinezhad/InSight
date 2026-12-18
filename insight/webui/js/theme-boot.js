// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Runs before the stylesheet paints anything, so a non-default theme doesn't
// flash the dark palette first. The server copy is authoritative and is
// reconciled once the app loads; this is only the cached last-known value.
//
// It has to resolve "follow my system" itself rather than replaying a cached
// result: the OS may have switched to dark since the app was last open, and
// caching the resolved theme would then paint the wrong one for a frame.
try {
  var cfg = JSON.parse(localStorage.getItem("insight.theme.cfg") || "null");
  var t = cfg && cfg.auto
    ? (matchMedia("(prefers-color-scheme: dark)").matches ? cfg.auto_dark : cfg.auto_light)
    : (cfg && cfg.theme);
  if (t) document.documentElement.setAttribute("data-theme", t);
} catch (e) { /* private mode — fall back to the :root default */ }
