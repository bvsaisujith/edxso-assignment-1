# Visual security assessment

Attack-surface map, risk heatmap and before/after retest evidence for the EDXSO AI
Studio demo. The rendered visual is
[`security-assessment.png`](security-assessment.png); the editable source is
[`security-assessment.html`](security-assessment.html).

![Security assessment: attack surface, risk heatmap and before/after evidence](security-assessment.png)

## What the visual shows

| Section | Contents |
| --- | --- |
| **1. Attack-surface map** | Six asset groups (Cloudflare edge, web/frontend bundle, API auth/endpoints, Postgres, Redis/workers/credits, host/monitoring/CI). Each card lists the asset, threats, controls, evidence files and residual risk. |
| **2. Findings risk heatmap** | Likelihood × impact matrix before remediation vs. after retest, plus the findings register with severity before and status after retest for F-01 to F-06. |
| **3. Before / after retest evidence** | Measured before/after results for four fixed findings: F-01 (database least privilege/RLS), F-02 (per-user scraping limits/alert), F-05 (Cloudflare edge rate limit) and F-06 (custom WAF rule). F-03 and F-04 are summarized in the footer. |

Raw evidence is under [`docs/evidence/`](../evidence/), and the full test method,
route map, findings register and limitations are in
[`docs/security.md`](../security.md). The separate trust-boundary diagram is in
[`trust-boundaries.md`](trust-boundaries.md).
