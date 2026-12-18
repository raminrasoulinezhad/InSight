// Copyright (c) 2026 Seyedramin Rasoulinezhad
// SPDX-License-Identifier: Apache-2.0
// Licensed under the Apache License, Version 2.0. You may obtain a copy at
// http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
// WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

// The page shown to a browser without a session. It shares nothing with the app.
const form = document.getElementById("signin");
const field = document.getElementById("passphrase");
const said = document.getElementById("signin-msg");

async function show(){
  const {passphrase} = await (await fetch("/api/login")).json();
  if (passphrase){ form.classList.remove("hidden"); field.focus(); }
  else said.textContent = "Open InSight from its icon, or run `insight` in a terminal.";
}

form.addEventListener("submit", async e => {
  e.preventDefault();
  said.textContent = "";
  try {
    const d = await (await fetch("/api/login", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({passphrase: field.value})})).json();
    if (d.ok){ localStorage.setItem("insight-key", d.key); location.replace("/"); return; }
    said.textContent = d.msg || "Could not sign in.";
  } catch(err){ said.textContent = "InSight is not running. Open it from its icon."; }
  field.select();
});

show().catch(() => { said.textContent = "InSight is not running. Open it from its icon."; });
