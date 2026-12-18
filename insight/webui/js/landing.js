// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// Between the icon and the app: keeps the key that belongs to the cookie just set.
// Other programs' pages on this computer get the cookie, but cannot read this.
const {key} = document.currentScript.dataset;
if (key) localStorage.setItem("insight-key", key);
const note = new URLSearchParams(location.search);
note.delete("ticket");
location.replace("/" + (note.size ? "?" + note : ""));
