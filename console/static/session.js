"use strict";

let csrfToken = "";
let signingOut = false;
const authStatus = document.getElementById("console-auth-status");

function showLogin() {
  csrfToken = "";
  if (signingOut) return;
  signingOut = true;
  location.replace("/login");
}

async function consoleRequest(path, {method = "GET", body} = {}) {
  if (signingOut) return null;
  const headers = {};
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {method, headers, body, credentials: "same-origin"});
  if (response.status === 401) {
    if (path === "/login") authStatus.textContent = "Invalid key";
    else showLogin();
  } else if (response.status === 403) {
    authStatus.textContent = "Not allowed for your role";
  }
  return response;
}

const loginForm = document.getElementById("console-login");
if (loginForm) {
  const input = document.getElementById("console-key");
  const submit = loginForm.querySelector("button");
  submit.disabled = false;
  loginForm.addEventListener("submit", async event => {
    event.preventDefault();
    authStatus.textContent = "";
    submit.disabled = true;
    try {
      const response = await consoleRequest("/login", {method: "POST", body: JSON.stringify({key: input.value})});
      if (response?.ok) {
        csrfToken = (await response.json()).csrf_token;
        input.value = "";
        location.replace("/");
      } else if (response && ![401, 403].includes(response.status)) {
        authStatus.textContent = "Sign in unavailable";
      }
    } catch {
      authStatus.textContent = "Sign in unavailable";
    } finally {
      input.value = "";
      submit.disabled = false;
    }
  });
}

document.getElementById("console-sign-out")?.addEventListener("click", async () => {
  // Without this request the session would stay valid on the server for up to an hour.
  try {
    const response = await consoleRequest("/logout", {method: "POST"});
    if (response?.ok) return showLogin();
  } catch { /* reported below */ }
  authStatus.textContent = "Sign out failed. You are still signed in.";
});
