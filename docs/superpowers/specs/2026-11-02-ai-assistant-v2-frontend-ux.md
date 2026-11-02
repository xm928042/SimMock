# AI Assistant V2 — Frontend Interaction & Visual Design

## Superseding product decision (2026-11-02)

This is a pre-launch V2-only product. The user explicitly rejected V1 frontend
compatibility and opted for a single V2 assistant entry point. The implemented
entry is the authenticated `/ai-assistant` workspace route in the global
navigation; the V1 floating dock is not mounted. The earlier opt-in/V1 fallback
language below is historical and no longer applies.

The user also superseded phase-by-phase CI gates: finish the V2 backend/frontend,
perform one consolidated final audit, then merge to `m1-foundation`. The user
will run local Agent-based runtime tests after delivery.

Date: 2026-11-02
Status: design baseline for Phase 5; implementation remains gated by Phases 1–4.
Applies to: frontend assistant components, stores/API contracts, and authenticated application shell.

## 1. Product direction

The current floating assistant is a compact V1 conversation dock. Keep it for short questions, navigation intents, manual references, and existing V1 action cards. Do not turn the 380px chat panel into a miniature workflow console.

Complex requests open a dedicated task workspace. The workspace is a review-and-control surface for a durable task, not a second chat window. Conversation context remains available, while plan and execution state are owned by the task/workflow API.

Principles:
- Conversation first, execution explicit: natural language starts the task; a visible, reviewable plan precedes every write.
- One source of truth: persisted task state is authoritative. UI state may hold drafts and transient presentation state only.
- No silent mutation: edits invalidate prior validation/approval; changed write payloads require a fresh preview and approval.
- Recover, don't reset: errors keep the prompt, plan edits, completed results, and task context visible.
- Progressive disclosure: summaries first; inputs, outputs, references, and diagnostics expand on demand.
- Preserve V1 behavior throughout opt-in rollout.

## 2. Information architecture

### Entry points
1. The floating assistant remains globally available on authenticated pages.
2. The compact dock remains the default for ordinary chat and navigation.
3. When the server identifies a multi-step task, show a concise summary and explicit “Open task workspace” action. Never silently replace chat with the workspace.
4. The workspace can be reopened from conversation/task history. Refresh restores the latest persisted state.
5. V2 remains opt-in until rollout gates pass. Existing V1 traffic must not be silently redirected to unfinished V2 endpoints.

### Desktop workspace
Use a full-page workbench surface within the authenticated application shell:
- Top bar: back to conversation, task goal/title, overall status, last-updated indicator, refresh.
- Left rail (about 280–340px): task overview, ordered step list, dependency/status indicators, completed/total count.
- Main panel: selected step detail or plan editor. Show tool, purpose, dependencies, input preview/editor, upstream output references, grant/approval requirements, result, and diagnostics.
- Conversation/context drawer: collapsible; shows original prompt and relevant clarifications without competing with the plan.
- Bottom action area: context-sensitive primary action (Review plan / Confirm plan / Approve step / Retry / Resume) and secondary actions (Pause / Cancel). Irreversible actions require clear confirmation.

At 1024–1279px, allow the step rail to collapse. On narrow widths use one column, a step selector, and stacked details.

### Mobile and narrow containers
- No fixed desktop-width columns or horizontal page scrolling.
- Keep task summary and current step visible.
- Convert the step list to a horizontal step strip or accessible selector.
- Stack details; replace dependency graph with a readable ordered dependency list.
- Sticky actions respect safe-area insets and never cover fields or keyboard focus.
- The dock remains inside the viewport; workspace does not depend on opening the dock.

## 3. Workspace content

### Task overview
Show goal, status and explanation, step completion count, timestamps when available, current blocker (input, permission, approval, dependency, offline), and whether this is a proposal or persisted/running task.

### Step list
Each row shows stable step number/key, concise title, tool/capability, status icon plus text, dependency labels, and server-provided duration/attempt count when available. Map typed server states; never infer state from display text. Unknown future states render neutrally and safely, never as runnable.

### Step detail
Stable section order:
1. Purpose and tool.
2. Dependencies and upstream outputs.
3. Inputs (read-only by default; editable only in explicit plan-edit mode).
4. Permission grant and approval requirements.
5. Execution state and attempts.
6. Result/output preview (server-redacted and size-limited).
7. Error details and recovery actions.

Typed output references show source step and field/path. Do not imply validity based only on a plausible label; display server validation state.

### Clarification cards
Missing or ambiguous input is a focused form, not prose buried in chat:
- Identify step and field, why it is needed, and whether required.
- Show suggestions only when supplied by planner/server and label them as suggestions.
- Allow edits and resubmission without losing the original prompt or prior answers.
- Validate locally for usability; server remains authoritative.
- Multiple answers can be completed independently while preserving valid answers.
- Skip/remove is offered only when the server permits it.

### Plan review and editing
Show the complete proposed plan and dependencies before execution.
- Edit supported inputs; reorder only when dependency constraints permit; add/remove only registered tools.
- Surface invalid graphs, unresolved references, and unknown tools inline.
- Every edit increments the local draft version and marks prior validation/approval stale.
- Every write step displays a concrete server-generated preview/digest before approval.
- Never auto-execute after edits, clarification, reconnect, or permission grant.
- Confirming the plan is separate from per-write approval.

### Grant and approval
Capability grant and per-step approval are separate concepts.
- Grant explains capability and scope; it does not approve a payload.
- Step approval shows exact target, operation, before/after preview, and impact summary.
- Disable approval while preview is loading, stale, missing, or failed.
- A stale digest requires fresh preview and another user review.
- Destructive operations use explicit destructive styling and confirmation copy.

### Execution controls
Pause, cancel, resume, retry, and refresh are available only when server state and semantics support them. Explain whether committed steps remain committed after cancellation. Tie retry to a specific failed step and server-provided idempotency semantics. Never promise a retry is safe without server confirmation. Reopen/refresh must not duplicate work.

## 4. Explicit task state machine

The presentation adapter maps typed server states to these user-facing states:

| UI state | Meaning | Primary UI |
|---|---|---|
| Drafting | Composing request or editing plan | Prompt/editor |
| Planning | Planner produces or validates proposal | Progress + preserved prompt |
| Needs input | Clarification unresolved | Clarification card |
| Awaiting permission | Capability grant required | Scope explanation + grant |
| Awaiting approval | Concrete write preview awaits approval | Preview + approve/reject |
| Ready | Prerequisites satisfied | Review/execute |
| Running | Steps executing | Step progress |
| Paused | Server confirms pause | Resume/cancel |
| Partially failed | Some steps succeeded, others failed | Preserve results + recover |
| Succeeded | Required steps and postconditions passed | Result summary |
| Failed | Cannot continue without intervention | Diagnosis + edit/retry |
| Cancelled | Server confirms cancellation | Read-only history |

These labels do not replace backend enums. The server enforces transitions. The UI never optimistically invents success.

## 5. Error, loading, and resilience

Every failure answers: what failed, what remains saved, and what can the user do next?
- Planner/validation failure: keep prompt and editable plan visible; show step/field diagnostics; allow edit/resubmit.
- Missing input: open the relevant clarification and retain other answers.
- Permission denied/revoked: explain missing scope; do not show an approval action that cannot succeed.
- Stale preview/digest: retain the step, refresh preview, require another review.
- Tool/runtime failure: preserve completed outputs; identify failed step; offer retry only when supported.
- Offline/timeout: mark data stale, retain local draft, offer refresh/reconnect. Browser disconnect does not imply task cancellation.
- Malformed/duplicate/out-of-order events: safely ignore or refresh authoritative state; never corrupt completed state.
- Partial failure: distinguish successful results, failed steps, and blocked downstream steps.
- Unknown state: neutral fallback and safe diagnostics; no blank screen or component crash.

Avoid dead-end copy such as “Could not verify the action list. Cancel and try again.” Every recoverable error needs a concrete next action.

## 6. Visual system

Follow the existing Minimalism / Swiss-style language and reuse frontend/src/styles/theme.css tokens:
- Neutral slate surfaces, one engineering-blue accent, restrained semantic status colors.
- Existing 8px base card/button radius and 4px compact controls; avoid oversized pill-heavy AI styling.
- Clear hierarchy: task title, section title, body, secondary metadata; monospace only for IDs, paths, code, and JSON.
- Use borders and spacing for grouping; avoid gradients, glowing borders, animated backgrounds, and decorative AI motifs.
- Status always includes text/icon; color is supplementary.
- Code/JSON previews use existing code conventions and scroll locally.
- Respect reduced-motion preferences; loading skeletons must not shift the whole layout.
- Empty states explain how to start.

## 7. Component boundaries

Proposed independently testable components:
- AssistantTaskWorkspace — page/surface composition and task actions.
- TaskHeader — goal, overall status, refresh/navigation.
- TaskStepList — ordered steps, dependencies, status.
- TaskStepDetail — selected step details and outputs.
- TaskPlanEditor — explicit draft editing and validation.
- TaskClarificationCard — typed missing/ambiguous input.
- TaskApprovalPanel — grant vs payload approval and preview.
- TaskExecutionTimeline — attempts and progress.
- TaskErrorPanel — typed diagnostics and recovery.
- AssistantConversationContext — original prompt and related chat.

Components receive typed props and emit intent events; they do not call workflow endpoints directly. A task store/composable owns the single state source, draft version, cancellation, refresh, and event reconciliation. A transport adapter isolates V1 stream events from V2 task APIs.

## 8. Frontend contracts

Define explicit TypeScript contracts for task summary/state, plan version/steps, typed dependencies/output references, clarification, grant requirements, approval preview/digest, step progress/attempt/output, typed errors/recovery hints, and stream event IDs/sequences/task versions.

Do not use any for V2 payloads or reuse V1 ActionCardState as the workflow contract. V1 action cards remain a compatibility adapter and retain their digest/preview/confirm invariants.

## 9. Accessibility, localization, and input

- Full keyboard operation for navigation, plan editing, step selection, approval, pause/cancel, and recovery.
- Visible focus indicators; restore focus after dialogs, drawers, route transitions, and validation errors.
- Announce task/step status changes and recoverable errors through suitable live regions; do not announce every token.
- Labels/descriptions for icon-only controls; semantic headings and landmarks.
- Preserve IME composition: Enter during Chinese/Japanese/Korean composition must not submit.
- Respect reduced motion and sufficient contrast.
- All UI copy uses existing i18n structure (zh-CN source and matching English schema); no hard-coded text.
- Use locale-aware date/time, duration, and number formatting.

## 10. Test acceptance matrix

### Store/state tests
- Allowed and forbidden task/step transitions.
- Plan edit invalidates validation and approvals.
- Clarification preserves unrelated answers and original prompt.
- Duplicate/out-of-order events cannot regress task version or completed steps.
- Unknown states render safely.
- Abort/refresh/reconnect cannot let stale requests overwrite newer state.

### Component tests
- Step list and dependency references.
- Clarification suggestions, required validation, and resubmission.
- Plan editing and invalid dependency diagnostics.
- Grant is not confused with per-step approval.
- Stale/missing/failed preview disables approval.
- Partial failure preserves successful outputs.
- Error recovery keeps prompt, plan, and context mounted.

### Integration/E2E
- V1 chat and action-card behavior remains unchanged.
- V2 proposal opens workspace only through explicit affordance.
- Full project → API → response template → upstream output reference flow.
- Refresh/reopen/reconnect restore persisted state without duplicate writes.
- Failed plan verification can be edited and resubmitted.
- Desktop, narrow dock, tablet, and mobile viewport coverage.
- Keyboard-only, focus restoration, IME, and accessible announcements.

### Required evidence
Record exact SHA, Node/package-manager versions, commands, exit codes, and counts for typecheck, unit/component tests, lint, production build, browser E2E at desktop/narrow/mobile widths, and keyboard/focus/accessibility checks. Authored tests or static guards alone are not acceptance.

## 11. Phase boundary and rollout

This document is a design baseline only. It does not mark Phase 5 started or complete and does not waive mandatory phase gates. Per .codex/AI_ASSISTANT_V2_GATES.md, Phase 5 implementation cannot begin until Phases 1–4 each complete Gate A, Gate B, and independent Gate C against the same final SHA.

Until then:
- Keep V1 dock and reliability fixes isolated.
- Do not wire controls to nonexistent V2 endpoints.
- Do not present fake local execution results as server state.
- Do not advertise unsupported pause/resume/retry semantics.
- Revise this design only through explicit, reviewable changes.
