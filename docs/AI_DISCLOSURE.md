# AI disclosure

This assignment was built with an AI coding agent (OpenCode running
DeepSeek V4.1 Flash) acting as a pair programmer on my own laptop. This file
records what the AI did, what I decided, and what I checked myself, as the
submission checklist requires.

## Tool

- **Tool:** OpenCode CLI/desktop agent, model `deepseek-v4.1-flash-free`.
- **Where it ran:** locally in the project workspace (`D:\projects\edxso`). It
  had shell access to the workspace only. It could not sign in to GitHub,
  Cloudflare or my email; for GitHub it used the already-authenticated local
  `git`/`gh` CLI session under my direction to commit, push task branches and
  open the PR.
- **Date:** 29–31 December 2026.

## What the AI did

| Area | AI contribution |
| --- | --- |
| Application | Drafted the FastAPI routes, JWT/Argon2 auth, credit reserve/capture/release SQL, RQ worker, reconciler, Prometheus metrics and structured logging. |
| Database hardening | Drafted migration `002_rls.sql` (non-owner `edxso_api`/`edxso_worker`/`edxso_exporter` roles, `FORCE ROW LEVEL SECURITY`, `SECURITY DEFINER` auth helpers) and `tests/test_security.py`. |
| Infrastructure | Drafted `docker-compose.yml`, Dockerfiles, nginx config, `deploy.sh`, `rollback.sh`, Prometheus/Alertmanager/Grafana provisioning, exporter, alert-sink and the Playwright synthetic check. |
| Tests and probes | Drafted the pytest suite, `tests/smoke.py`, the k6 script, the scraping probe and the CI gate scripts (`bundle_guard.py`, `pip_audit_gate.py`, `trivy_gate.py`). |
| CI | Drafted `.github/workflows/ci.yml`. |
| Docs | Drafted the README, runbooks, diagrams, postmortem, security and load-test reports, and this disclosure. |

## What I did and verified myself

- **Decisions:** chose the stack, the credit model (reserve then capture, single
  capture/release per job), the hardening design and what to cut. I configured
  the local `.env` with my own random secrets and own the
  `thedeploymentlab.app` domain used for the `edxso-1` tunnel subdomain.
- **Ran and observed every measurement:** all numbers in `docs/load-test.md`,
  the alert timing in `docs/evidence/alert-demo/`, the pytest runs, the scan
  outputs in `docs/evidence/scans/` and the security before/after evidence
  were produced by commands run on my machine, not estimated by the AI. I
  re-ran the failing checks after each hardening fix.
- **Designed the fictional postmortem** (incident numbers, timeline, refund
  table) and reviewed it for the brief's constraints; it is clearly marked
  fictional.
- **Cloudflare account work** (tunnel creation, token, WAF rule, rate-limit
  rule, and the Security Events screenshots) is done by me in the Cloudflare
  dashboard; the AI only wrote the step-by-step runbook and ran HTTP probes
  against my hostname to verify the rules took effect. The tunnel token was
  never shared with the AI or written to any tracked file.
- **GitHub work:** I created the repository and ran `gh auth login` myself.
  Local git commits, pushing the task branches and opening the pull request
  were executed by the AI through that already-authenticated session under my
  direction; I review and merge the PR myself.

## What the AI did not do

- It did not invent or estimate any performance number. Where a value was not
  measured it is written as "not measured" rather than filled in.
- It did not merge the pull request or alter branch protections.
- It did not receive or write any real credential, tunnel token, personal data
  or real user data. All test accounts use `@example.com` and are synthetic.
  Setup passwords and expired JWTs in the raw k6 summary JSON files were
  redacted before committing.

## Known AI-introduced mistakes that were caught and fixed

- The first monitoring iteration left a stale-upstream 502 after an API
  container recreate; nginx now re-resolves `api` via Docker DNS.
- The first RLS draft used a metric label `bucket` while the Prometheus alert
  queried `rate_limit_hits_total` without labels; both were aligned to
  `reason` after reviewing rule output.
- `tests/conftest.py` initially hard-coded Redis host `redis` for the test DB;
  the first GitHub Actions run failed on `localhost` and the test URL is now
  derived from the environment's `REDIS_URL`.
- Gitleaks flagged the public Python base-image `GPG_KEY` fingerprint inside
  the raw Trivy JSON report; `.gitleaks.toml` now has one narrow, path-scoped
  allowlist entry for that exact public value, and the default rules remain
  active (verified with a self-test finding).
- An earlier draft credited the sqlmap 403 (error 1010) to a custom WAF rule;
  Cloudflare Security Analytics showed `Custom rule requests 0` and `Browser
  integrity check 5`, so the docs were corrected, the browser-check attribution
  recorded, and the missing custom rule added as open finding F-06. I then
  added the custom WAF rule in the Cloudflare dashboard and captured its
  Security Events screenshot (IP column hidden in logs settings); the AI
  retested it (normal-UA `../` traversal query and scanner UAs → Cloudflare 403,
  plain API → 401, `/healthz` → 200), documented the dashboard event
  (`waf-block.png`, Rule ID `b9f66a1d379a46f0bf2309f47f3482ad`), and closed
  F-06 with the response and dashboard evidence.
