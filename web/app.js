"use strict";

// The browser only ever talks to the relative /api path on this origin.
// Nginx proxies /api to the private FastAPI service.
const API = "/api";
const TOKEN_KEY = "edxso_token";

const el = (id) => document.getElementById(id);
const state = {
  token: sessionStorage.getItem(TOKEN_KEY) || "",
  mode: "login",
  pollTimer: null,
  submitting: false,
  lastJobs: [],
};

function show(node, visible) {
  node.classList.toggle("hidden", !visible);
}

function setAuthMode(mode) {
  state.mode = mode;
  el("tab-login").classList.toggle("active", mode === "login");
  el("tab-register").classList.toggle("active", mode === "register");
  el("auth-submit").textContent = mode === "login" ? "Log in" : "Create account";
  el("password").autocomplete = mode === "login" ? "current-password" : "new-password";
  show(el("auth-error"), false);
}

function authError(message) {
  const box = el("auth-error");
  box.textContent = message;
  show(box, Boolean(message));
}

function generateMessage(message, isError) {
  const box = el("generate-message");
  if (!message) {
    show(box, false);
    return;
  }
  box.textContent = message;
  box.classList.toggle("error", Boolean(isError));
  show(box, true);
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body) headers.set("Content-Type", "application/json");
  if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
  let response;
  try {
    response = await fetch(`${API}${path}`, { ...options, headers });
  } catch (_err) {
    throw new Error("Network error. Please try again.");
  }
  let data = {};
  try {
    data = await response.json();
  } catch (_err) {
    data = {};
  }
  if (response.status === 401 && path !== "/auth/login" && path !== "/auth/register") {
    logout("Your session expired. Please log in again.");
    throw new Error("Session expired");
  }
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Request failed";
    throw new Error(detail);
  }
  return { data, response };
}

function logout(message) {
  state.token = "";
  sessionStorage.removeItem(TOKEN_KEY);
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  el("email").value = "";
  el("password").value = "";
  show(el("dashboard-view"), false);
  show(el("session-bar"), false);
  show(el("auth-view"), true);
  if (message) authError(message);
}

function renderWallet(me) {
  el("wallet-available").textContent = String(me.wallet.available);
  el("wallet-reserved").textContent = String(me.wallet.reserved);
  el("wallet-balance").textContent = String(me.wallet.balance);
  el("job-cost").textContent = String(me.job_cost);
  const canGenerate = me.wallet.available >= me.job_cost && !state.submitting;
  el("generate-btn").disabled = !canGenerate;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function renderJobs(jobs) {
  const list = el("jobs-list");
  list.replaceChildren();
  show(el("jobs-empty"), jobs.length === 0);

  for (const job of jobs) {
    const row = document.createElement("li");
    row.className = "job-row";

    const main = document.createElement("div");
    main.className = "job-main";

    const id = document.createElement("span");
    id.className = "job-id";
    id.textContent = job.id;
    main.appendChild(id);

    const meta = document.createElement("span");
    meta.className = "job-meta";
    const parts = [
      `attempt ${job.attempt}/${job.max_attempts}`,
      `${job.cost} credits`,
      `created ${formatTime(job.created_at)}`,
    ];
    if (job.finished_at) parts.push(`finished ${formatTime(job.finished_at)}`);
    meta.textContent = parts.join(" · ");
    main.appendChild(meta);

    if (job.status === "failed" && job.error) {
      const error = document.createElement("span");
      error.className = "job-error";
      error.textContent = job.error;
      main.appendChild(error);
    }

    const badge = document.createElement("span");
    badge.className = `badge status-${job.status}`;
    badge.textContent = job.status;

    row.appendChild(main);
    row.appendChild(badge);
    list.appendChild(row);
  }
}

async function loadMe() {
  const { data } = await api("/me");
  el("user-email").textContent = data.user.email;
  renderWallet(data);
}

async function loadJobs() {
  const { data } = await api("/jobs?limit=20");
  state.lastJobs = data.items;
  renderJobs(state.lastJobs);
}

async function refreshDashboard() {
  await Promise.all([loadMe(), loadJobs()]);
}

async function enterDashboard() {
  show(el("auth-view"), false);
  show(el("dashboard-view"), true);
  show(el("session-bar"), true);
  authError("");
  generateMessage("");
  await refreshDashboard();
  if (!state.pollTimer) {
    state.pollTimer = setInterval(async () => {
      if (!state.token) return;
      try {
        await refreshDashboard();
      } catch (_err) {
        // 401 already handled in api()
      }
    }, 3000);
  }
}

async function handleAuthSubmit(event) {
  event.preventDefault();
  authError("");
  const email = el("email").value.trim();
  const password = el("password").value;
  if (!email || !password) {
    authError("Enter your email and password.");
    return;
  }
  const submit = el("auth-submit");
  submit.disabled = true;
  try {
    const endpoint = state.mode === "login" ? "/auth/login" : "/auth/register";
    const { data } = await api(endpoint, {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    state.token = data.access_token;
    sessionStorage.setItem(TOKEN_KEY, state.token);
    el("password").value = "";
    await enterDashboard();
  } catch (err) {
    authError(err.message || "Authentication failed");
  } finally {
    submit.disabled = false;
  }
}

function newIdempotencyKey() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function handleGenerate() {
  if (state.submitting) return;
  state.submitting = true;
  const button = el("generate-btn");
  button.disabled = true;
  generateMessage("Submitting job…", false);
  try {
    const key = newIdempotencyKey();
    const { data } = await api("/generate", {
      method: "POST",
      headers: { "Idempotency-Key": key },
      body: JSON.stringify({}),
    });
    generateMessage(
      data.created
        ? `Job accepted (${data.status}). Credits are reserved until it finishes.`
        : `Replayed existing job (${data.status}). No new charge.`,
      false
    );
    await refreshDashboard();
  } catch (err) {
    generateMessage(err.message || "Could not create job", true);
    try {
      await loadMe();
    } catch (_err) {
      // ignore
    }
  } finally {
    state.submitting = false;
    button.disabled = false;
  }
}

function bindEvents() {
  el("tab-login").addEventListener("click", () => setAuthMode("login"));
  el("tab-register").addEventListener("click", () => setAuthMode("register"));
  el("auth-form").addEventListener("submit", handleAuthSubmit);
  el("logout-btn").addEventListener("click", () => logout(""));
  el("generate-btn").addEventListener("click", handleGenerate);
  el("refresh-btn").addEventListener("click", async () => {
    try {
      await refreshDashboard();
    } catch (_err) {
      // handled by api()
    }
  });
}

async function init() {
  bindEvents();
  setAuthMode("login");
  if (state.token) {
    try {
      await enterDashboard();
    } catch (_err) {
      logout("");
    }
  }
}

document.addEventListener("DOMContentLoaded", init);
