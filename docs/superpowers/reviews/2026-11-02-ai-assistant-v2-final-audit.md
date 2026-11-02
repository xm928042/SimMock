# AI Assistant V2 — Final Source Audit

Date: 2026-11-02

## Audited revision

- Feature branch: `feature/ai-assistant-v2`
- Audited source head before this report: `8be694b623a573adb6af226f1f8f690b33798ef1`
- Integration base: `m1-foundation` (`42b92f9cc989e54b4280270f47ddb9cae229bfe1`)
- Compare at audit time: 258 commits ahead, 0 behind.
- Review mode: consolidated source/code inspection of backend contracts, planner,
  registry, executors, workflow transitions, API authorization, migration/DDL,
  frontend route, workspace, and localization.

## Findings resolved during implementation

1. **Failure-path step lookup used an undefined variable.** The workflow now records
   errors against the claimed step key.
2. **Untrusted page context was persisted without sanitization.** Only the sanitized
   planner context is stored with the task.
3. **Missing required tool fields could appear as approval-ready.** Registry
   validation issues are materialized as user-visible clarification questions;
   approval and execution are blocked until those questions are resolved.
4. **Failed steps could be re-executed without an explicit retry.** Execution now
   claims pending steps only; retry resets the selected failed step to a fresh
   approval state.
5. **Expired worker leases could leave tasks stuck.** Expired running steps are
   reclaimed, with attempt limits; concurrent continuation requests preserve the
   running state rather than incorrectly marking an active task blocked.
6. **Nested step-output references were not resolved for capability-grant scope.**
   Grant resolution now traverses restricted JSON Pointer paths and validates
   integer IDs before authorization.
7. **Template creation bypassed normal domain invariants.** The V2 executor now
   validates through existing schemas and applies default-template locking,
   upstream-reference indexing, audit logging, and initial example versioning.
8. **An upstream API from another project could be referenced.** The executor
   verifies that source and target APIs belong to the same project.
9. **The workspace was mounted globally in the page flow.** V2 now has a dedicated
   authenticated `/ai-assistant` route and global navigation entry; the V1 dock
   is not mounted as a fallback.
10. **The concrete upstream-session requirement was implicit.** The planner and
    workspace now tell users to reuse the same `X-Mock-Session` header for
    session-specific response chaining.

## Security and data-integrity review

- Task reads and mutations are scoped to the authenticated task owner.
- Project writes are re-authorized immediately before execution.
- Capability grants and per-step approval digests are separate checks.
- Typed step-output references are resolved only from completed outputs.
- Current V2 write executors perform database mutations and step completion in
  the same transaction.
- Project/API/template creation records audit data; template creation also records
  its initial version and maintains the single-default invariant.
- Upstream API references are project-scoped; session-specific behavior uses the
  existing upstream snapshot service.
- The migration, ORM model and bootstrap schema contain the V2 task/step records
  and pause/resume/context fields.
- Frontend entry is V2-only; no V1 dock fallback is mounted.

## Scope

The current first-party V2 write registry exposes the creation workflow needed by
the agreed end-to-end scenario: `project.create`, `api.create`, and
`api_example.create`. It supports typed DAG dependencies, random Faker username
templates, and a second API template backed by the first API's response snapshot.
No destructive/delete tool is registered.

## Verification boundary

- CI was not run, as explicitly requested.
- Backend runtime tests, frontend typecheck/build, browser tests, and local Agent
  execution were not run in this environment. No claim is made that they passed.
- The user will perform local Agent startup and end-to-end runtime validation after
  merge. The core acceptance scenario to exercise is: create project
  `test0101`; create GET `/test01` with a random username response; create GET
  `/test02` whose JSON `username` comes from the prior `test01` response; call
  both with the same `X-Mock-Session`.

## Audit conclusion

Source-level high-risk issues found during the consolidated review were corrected
before this report. This is a code-inspection conclusion only, not a substitute for
the user's local runtime validation.
