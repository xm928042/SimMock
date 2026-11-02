# AI Assistant V2 — mandatory phase gates

This policy is specific to the V2 refactor and supplements the repository-wide
Definition of Done in AGENTS.md.

## Model requirement

- Implementation, adversarial audit, test-engineering review, and structured
  second-pass review must use GPT-6 or a higher model.
- No GPT-5.x or other lower-tier model may author, modify, approve, or review V2
  code or gate evidence.
- Each report records the model/version actually visible to that session.
- If the platform cannot verify a GPT-6+ model for a required role, that gate is
  BLOCKED. Do not downgrade, infer a model identity, or claim equivalent assurance.
- GitHub connectors and CI runners execute repository operations and tests; they
  are not reasoning/review models. The current web session performs review roles
  sequentially; no subagent or separate reviewer session is assumed.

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

### Gate C — structured second-pass review (same-session, not independent)

- After Gates A and B, the same GPT-6-or-higher session performs a fresh,
  separately documented second pass over the exact diff and A/B evidence.
- Re-open relevant source and tests; challenge assumptions, check finding
  dispositions, and verify that evidence supports every PASS claim.
- Record model, session label, exact commit SHA/range, findings, disposition,
  timestamp, and explicitly state: “same-session second-pass; not independent”.
- Do not claim independent third-party assurance. A separate reviewer may be
  added if actually available, but is not a mandatory platform-impossible gate.

## Phase transition

A phase is DONE only when A, B and C all say PASS against the same final commit.
Any source change after sign-off reopens affected gates. No next-phase code,
migration, endpoint or UI work may begin while a prior phase is BLOCKED/PENDING.
Only changes needed to complete or repair the current phase are permitted.

## Current register

| Phase | Adversarial audit | Test engineering | Same-session second pass | Phase status |
|---|---|---|---|---|
| 1 — planning contracts/registry | PENDING (A-01 fixed; broader audit in progress) | PENDING (113 focused tests + ordinary CI PASS on e981efc; full backend regression and migration upgrade/downgrade pending) | PENDING | BLOCKED |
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


## Latest evidence refresh — 2026-11-02

- Candidate commit: `e981efcaba9d79e5af3dedd8c8fe95dcfe32e4ea`.
- V2 phase-gates workflow: run `41410483225`, job `125162163827` succeeded.
  Ruff passed; V2 planner/registry suite: **113 passed in 4.58s** on Python
  3.13.17 / MySQL 8.0.46. The backend-regression job was skipped by the
  fast-push policy; this is not full regression evidence.
- Ordinary CI: run `41410483125`; backend and frontend jobs succeeded.
  Frontend typecheck, script tests and production build passed; backend Ruff,
  generated diagnostics/locale-map checks and compile check passed.
- Gate B remains PENDING: full backend regression and isolated migration
  upgrade/downgrade evidence are not present for this candidate.
- Gate A remains PENDING: A-01 is fixed and tested; full threat-model and
  caller-path review is not complete.
- Gate C remains PENDING: same-session second-pass review must be completed on the exact candidate SHA.
- Phase 1 remains BLOCKED. No Phase 2 work is authorized.


## Latest CI refresh — 2026-11-02 (candidate `4ba41501b42fdf1b1fc65f53d6b8c392727722c2`)

- V2 workflow run `41412303921` completed successfully. Job
  `phase-1-contracts` (`125167889364`) passed Ruff, generated diagnostics /
  locale-map checks, and `pytest -q tests/test_ai_assistant_v2_planner.py`:
  **113 passed in 4.60s**, Python 3.13.17, MySQL 8.0.46, test DB
  `mockapi_test`. A non-fatal pytest-asyncio fixture-loop-scope deprecation
  warning remains. Job `backend-regression` (`125167891756`) was skipped.
- Ordinary CI run `41412303890` completed successfully. Backend Ruff,
  diagnostics, locale-map and compile checks passed. Frontend typecheck passed,
  script assertions reported **35 passed**, and production build succeeded.
  Build emitted existing Rollup annotation and large-chunk warnings.
- These results are scoped evidence only. Full backend regression is not
  established for this SHA; Gate B remains PENDING.
- The additional review of legacy delete-impact snapshots and write/undo paths
  found careful snapshot binding and post-token row-lock/recheck patterns in
  the inspected paths. This remains a scoped legacy V1 observation, not proof
  of V2 runtime authorization or concurrency correctness. No new confirmed
  exploitable issue is recorded from this pass.
- Gate A remains PENDING pending complete V2 threat-model and runtime-path
  coverage. Gate C remains PENDING pending a documented same-session second pass on the
  exact final SHA. Phase 1 remains BLOCKED; Phase 2 remains NOT STARTED.

## Latest CI refresh — 2026-11-02

- Candidate commit: `0ba0a2129ee03d07ba87de1dac6996b9ad45a90d`.
- Ordinary CI run `41411455216` completed successfully. Backend Ruff,
  generated diagnostics/locale-map checks and Python compile check passed;
  frontend typecheck, script tests and production build passed.
- V2 phase-gates run `41411455169`: `phase-1-contracts` job
  `125167156561` completed successfully, including Ruff, generated checks,
  and the planner/registry test command. The `backend-regression` job was
  skipped by the fast-push policy; this is not full regression evidence.
- The V2 focused job's success does not close Gate B: full backend regression
  is still outstanding on this candidate. Phase 1 introduces no schema
  migration, so migration upgrade/downgrade testing is not applicable to this
  phase; it remains required for a later schema-changing phase.
- Gate A remains PENDING; the scoped legacy caller-path review found no
  confirmed bypass but does not establish the V2 runtime threat model.
- Gate C remains PENDING pending a documented same-session second pass on the exact final SHA.
- Phase 1 remains BLOCKED; Phase 2 remains NOT STARTED.

## Adversarial caller-path review refresh — 2026-11-02

- Reviewed legacy assistant route entry points, conversation ownership,
  project write-membership dependency, grant checks, confirmation-token
  consumption, and template/SQL/delete/undo service paths.
- No confirmed authorization bypass was established in this scoped review.
  This is not a Gate A pass: full V2 threat-model coverage and runtime
  reachability remain outstanding; V2 currently has no execution runtime.
- Gate B evidence remains focused V2 **113 passed** and ordinary CI success
  on candidate `e981efc`; full backend regression remains outstanding for
  the current candidate. No migration is introduced in Phase 1; migration
  upgrade/downgrade evidence is required when a schema-changing phase occurs.
- Gate C remains pending a documented same-session second-pass review.
- Phase 1 remains BLOCKED; Phase 2 remains NOT STARTED.
