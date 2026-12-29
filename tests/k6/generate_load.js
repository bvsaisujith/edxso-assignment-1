// k6 load test: 50 separate users each create one generation job concurrently
// and poll until the job finishes.
//
// Run directly against the local stack (never through Cloudflare):
//   k6 run -e BASE_URL=http://127.0.0.1:18080 -e USERS=50 tests/k6/generate_load.js
//
// Optional env:
//   USERS=50  POLL_SECONDS=2  MAX_WAIT_SECONDS=2400
import http from "k6/http";
import { check, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";

const BASE = (__ENV.BASE_URL || "http://127.0.0.1:18080").replace(/\/$/, "");
const USERS = parseInt(__ENV.USERS || "50", 10);
const POLL_SECONDS = parseFloat(__ENV.POLL_SECONDS || "2");
const MAX_WAIT_SECONDS = parseInt(__ENV.MAX_WAIT_SECONDS || "2400", 10);
const JSON_HEADERS = { "Content-Type": "application/json" };

export const options = {
  scenarios: {
    generate: {
      executor: "per-vu-iterations",
      vus: USERS,
      iterations: 1,
      maxDuration: `${MAX_WAIT_SECONDS + 120}s`,
      gracefulStop: "30s",
    },
  },
  thresholds: {
    checks: ["rate>0.99"],
    http_req_failed: ["rate<0.01"],
    "http_req_duration{endpoint:generate}": ["p(95)<2000"],
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "max"],
};

const jobsSucceeded = new Counter("jobs_succeeded");
const jobsFailed = new Counter("jobs_failed");
const jobTimeToTerminal = new Trend("job_time_to_terminal", true);
const generateAccepted = new Rate("generate_accepted");

export function setup() {
  const runId = `${Date.now()}`;
  const accounts = [];
  for (let i = 0; i < USERS; i++) {
    const email = `load-${runId}-${i}@example.com`;
    const password = `LoadTest-${runId}-${i}!`;
    const response = http.post(
      `${BASE}/api/auth/register`,
      JSON.stringify({ email, password }),
      { headers: JSON_HEADERS, tags: { endpoint: "register" } }
    );
    if (response.status !== 201) {
      throw new Error(`setup register ${i} failed: HTTP ${response.status}: ${response.body}`);
    }
    accounts.push({ email, token: response.json("access_token") });
  }
  return { accounts, runId };
}

export default function (data) {
  const count = data.accounts.length;
  const account = data.accounts[((__VU - 1) % count + count) % count];
  const headers = { ...JSON_HEADERS, Authorization: `Bearer ${account.token}` };
  const idempotencyKey = `load-${data.runId}-vu${__VU}-${Date.now()}`;

  const startedAt = Date.now();
  const gen = http.post(`${BASE}/api/generate`, "{}", {
    headers: { ...headers, "Idempotency-Key": idempotencyKey },
    tags: { endpoint: "generate", name: "POST /api/generate" },
  });
  const accepted = check(gen, {
    "generate returned 202": (r) => r.status === 202,
    "generate returned a job id": (r) => {
      try {
        return typeof r.json("job_id") === "string";
      } catch (_err) {
        return false;
      }
    },
  });
  generateAccepted.add(accepted);
  if (!accepted) {
    jobsFailed.add(1);
    return;
  }

  const jobId = gen.json("job_id");
  const deadline = Date.now() + MAX_WAIT_SECONDS * 1000;
  let status = "unknown";
  while (Date.now() < deadline) {
    sleep(POLL_SECONDS);
    const poll = http.get(`${BASE}/api/jobs/${jobId}`, {
      headers,
      tags: { endpoint: "poll", name: "GET /api/jobs/{id}" },
    });
    if (poll.status !== 200) continue;
    status = poll.json("status");
    if (status === "succeeded" || status === "failed") break;
  }

  // k6 Trend(..., true) expects milliseconds and renders it as a duration.
  jobTimeToTerminal.add(Date.now() - startedAt);
  if (status === "succeeded") jobsSucceeded.add(1);
  else jobsFailed.add(1);
  check(status, { "job ended succeeded": (s) => s === "succeeded" });
}
