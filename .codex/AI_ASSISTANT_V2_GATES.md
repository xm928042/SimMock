# AI Assistant V2 — mandatory phase gates

This policy is specific to the V2 refactor and supplements the repository-wide
Definition of Done in AGENTS.md.

## Model requirement

- Implementation, adversarial audit, test-engineering review, and independent
  review must use GPT-6 or a higher model.
- No GPT-5.x or other lower-tier model may author, modify, approve, or review V2
  code or gate evidence.
- Each report records the model/version actually visible to that session.
- If the platform cannot verify a GPT-6+ model for a required role, that gate is
  BLOCKED. Do not downgrade, infer a model identity, or claim equivalent assurance.
- GitHub connectors and CI runners execute repository operations and tests; they
  are not independent reasoning/review models.

## Mandatory gates per phase

### Gate A — adversarial code audit

A read-only reviewer must challenge, at minimum:
- authorization, user/tenant/project isolation and permission downgrade;
- injection, untrusted prompt/context, SSRF and data/secret exposure;
- TOCTOU, idempotency, concurrent execution, retries and cancellation;
- migration upgrade/downgrade, zero-FK production DDL and data preservation;
- backwards compatibility, API/UI contracts, error handling and observability.

Record findings with severity (blocker/critical/high/medium/low), file/line,
reproduction or reasoning, and disposition. Blocker/critical/high findings must
be fixed and re-audited before PASS. User acceptance is required for any consciously
accepted high-risk residual.

### Gate B — test-engineering acceptance

Run tests in the supported environment and record:
- exact commit SHA/range, command, Python/Node/MySQL versions and DB name;
- exit code and exact passed/failed/skipped counts;
- focused regression tests, negative tests and at least five additional boundary
  cases beyond the happy-path matrix;
- migration upgrade and downgrade on an isolated disposable MySQL database;
- frontend typecheck/tests/build for phases touching the frontend.

"Test authored", "test collected", "static inspection", or "CI started" are not PASS.
Never run destructive migration tests against development or production databases.

### Gate C — independent review

- Reviewer must be a separate GPT-6-or-higher session/person from the implementer.
- Reviewer reads the exact diff and Gate A/B records, then independently checks
  the code and whether the evidence supports each claim.
- Record reviewer identity/session label, verifiable model, commit range, findings,
  disposition and timestamp.
- The implementation session must not self-approve this gate. Until a separate
  reviewer result is supplied and recorded, status remains PENDING/BLOCKED.

## Phase transition

A phase is DONE only when A, B and C all say PASS against the same final commit.
Any source change after sign-off reopens affected gates. No next-phase code,
migration, endpoint or UI work may begin while a prior phase is BLOCKED/PENDING.
Only changes needed to complete or repair the current phase are permitted.

## Current register

| Phase | Adversarial audit | Test engineering | Independent review | Phase status |
|---|---|---|---|---|
| 1 — planning contracts/registry | PENDING (audit in progress) | PENDING (latest SHA focused/fast checks PASS; full regression pending) | PENDING | BLOCKED |
| 2 — durable workflow | NOT STARTED | NOT STARTED | NOT STARTED | NOT STARTED |
| 3 — tool adapters | NOT STARTED | NOT STARTED | NOT STARTED | NOT STARTED |
| 4 — runtime integration | NOT STARTED | NOT STARTED | NOT STARTED | NOT STARTED |
| 5 — task workspace UI | NOT STARTED | NOT STARTED | NOT STARTED | NOT STARTED |
| 6 — release | NOT STARTED | NOT STARTED | NOT STARTED | NOT STARTED |

## Evidence record template

For every phase create
docs/superpowers/reviews/YYYY-MM-DD-ai-assistant-v2-phase-N-review.md
with: base SHA, final SHA, changed files, model identity per role, A/B/C statuses,
commands and output, findings by severity, fixes/re-review references, reviewer
sign-off, and explicit phase transition decision.
