# MEDORA – Agent Activity Dashboard Fix Report

**Date:** 2026-12-30 (IST) / 2026-12-29 (UTC)
**Target Page:** `http://localhost:5173/agents` ([AgentActivityPage.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AgentActivityPage.tsx))
**Scope:** Workflow status mismatch, floating bottom navigation overlap, Agent vs Workflow clarity, live data/refresh synchronization, and 7-scenario verification.

---

## 1. Root Causes Identified

### Issue 1 – Workflow Status Mismatch (Top Strip vs. 7 Cards)
- On page load / refresh, `AgentActivityPage.tsx` called `listExecutions(1)` and updated **only** `orchExecId` and `backendAgentStatuses`.
- It **never** fetched the full execution record (`GET /api/v1/ai/execution/{execution_id}`) or hydrated `DataContext.lastAgentRun`.
- As a result:
  - The **top progress strip** (`FLOW_AGENTS`) read `backendAgentStatuses[agentId]` → displayed `Completed · Completed · Completed · Completed · Skipped`.
  - All **7 cards below** read **only** `lastAgentRun.stageStates` → stayed stuck at `IDLE` (**`Not Started`**).
- Additionally, `DataContext.applyOrchestrationResult()` previously ignored `orch.approval_status` and `orch.status` on hydration and collapsed `skipped` into `IDLE`.

### Issue 2 – Floating Bottom Navigation Overlap
- [SpatialShell.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/components/SpatialShell.tsx) used `pb-28` (`112px`), which left insufficient clearance on smaller/standard viewports when the 7th card wrapped alone onto the final row behind the fixed bottom glass dock (`fixed bottom-4`).

### Issue 3 – Agent vs. Workflow Clarity
- All 7 cards shared the exact same chrome and lacked:
  - A clear distinction between **Agent Steps (5)** vs. **Workflow Gates (2)**.
  - Explicit **`Skipped`** badge state (previously collapsed to `Not Started`).
  - Per-card **last execution UTC timestamp** from the backend execution record.
  - Consistent button wording (`Start Coordination` → **`Find a Hospital`**).

---

## 2. Fixes Applied

| File | Changes |
|---|---|
| [frontend/src/lib/api.ts](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/lib/api.ts) | Added `getExecutionDetail(executionId)` calling `GET /api/v1/ai/execution/{execution_id}` and extended `OrchestrateResponse` with `approval_status`, `updated_at_utc`, `agents`, and `decision_history`. |
| [frontend/src/context/DataContext.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/context/DataContext.tsx) | Updated `applyOrchestrationResult()` to faithfully map `orch.status`, `orch.approval_status`, `orch.decision_history`, and `dynamic_replanning` (`completed` / `failed` / `running`) so hydrated runs preserve real approval/rejection/cancel state. |
| [frontend/src/components/SpatialShell.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/components/SpatialShell.tsx) | Increased scrollable layout bottom padding from `pb-28` to **`pb-36 sm:pb-32`** so card 7 clears the floating bottom glass dock across mobile, tablet, and desktop widths (preserving glassmorphism styling). |
| [frontend/src/pages/AgentActivityPage.tsx](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/frontend/src/pages/AgentActivityPage.tsx) | Added `hydrateFromFullExecution()` + `resolveCardState()` single source of truth driving **both** the top flow strip and all 7 cards; added explicit `SKIPPED` badge state; auto-refreshes full execution on mount and on WebSocket lifecycle events (`approval_*`, `replanning_*`, `workflow_cancelled`); added explicit empty-state notice when no active workflow exists; clearly tagged **Agent Step (5)** vs. **Workflow Gate (2)** with per-card UTC timestamps, execution result summary, `View details →`, and Admin-only `agent_id`; added `pb-8` + `pb-6` extra bottom grid clearance; aligned copy to **Find a Hospital**. |

---

## 3. Card Role Classification (5 Agent Steps + 2 Workflow Gates)

| Card | Kind | Backend Key / Source | Information Shown |
|---|---|---|---|
| 1. Emergency Assessment | **Agent Step** | `emergency_intelligence` | Status, `agent_id` (Admin), request ID, validated severity/specialty, last run UTC, `View details` |
| 2. Hospital Information | **Agent Step** | `hospital_intelligence` | Status, `agent_id` (Admin), open/limited/closed counts or forecast update, last run UTC, `View details` |
| 3. Recommended Hospital | **Agent Step** | `intelligent_dispatch` | Status, `agent_id` (Admin), top match, distance, excluded count, last run UTC, `View details` |
| 4. Find Best Hospital | **Agent Step** | `resource_optimization` | Status, `agent_id` (Admin), CP-SAT result / error message, last run UTC, `View details` |
| 5. Coordination Process | **Workflow Gate** | `execution.status` (LangGraph) | Distinct pink/glass accent, workflow/reference ID, status (`Paused for Review`, `Completed`, etc.), last update UTC, `View details` |
| 6. Approval Required | **Workflow Gate** | `execution.approval_status` | Distinct pink/glass accent, workflow/reference ID, decision status (`Waiting for Approval`, `Completed`, etc.), last update UTC, `View details` |
| 7. Find Another Hospital | **Agent Step** | `dynamic_replanning` | Status (`Skipped` when no change event, `Completed`, `Failed`), reason/result, last run UTC, `View details` |

---

## 4. Verification Results

### A. 7-Scenario Backend + Parity Test Suite (`8 / 8 PASSED`)
Executed via `C:\Users\merwi\anaconda3\python.exe scratch\verify_agent_dashboard_scenarios.py` against `ai_engine_api.main:app` (`TestClient`, real XGBoost + OR-Tools CP-SAT + LangGraph + strict JWT auth, isolated temp SQLite store with **zero live Supabase mutations**):

| Scenario | Result | Card States (Top Strip Matches All 7 Cards) |
|---|:---:|---|
| 1. No active workflow | **PASS** | All 7 cards & top strip: `IDLE` (`Not Started`) |
| 2. New emergency registered (`EMG-DASH-701`) | **PASS** | `HTTP 201`, `status=registered`, 0 executions yet |
| 3. Emergency assessment completed | **PASS** | `EXEC-007E835F5A`: `emergency=COMPLETED` (matches top strip) |
| 4. Hospital info, dispatch & optimization | **PASS** | `hospital=COMPLETED`, `dispatch=COMPLETED`, `optimization=COMPLETED`, `replanning=SKIPPED` |
| 5. Human approval pending | **PASS** | `orchestrator=INTERRUPTED`, `approval=ESCALATED`, `approval_status=pending` |
| 5b. Simulated browser refresh parity | **PASS** | Re-fetched `listExecutions(1)` → `getExecutionDetail()` → exact match (`match=True`) |
| 6. Rejection & dynamic replanning | **PASS** | `reject=200`, `replan=200`, original `replanning=COMPLETED`, backup execution `EXEC-E8FA3D552C` assigned to **`H042`** |
| 7. Final allocation approval | **PASS** | `approve=200` on `EXEC-E8FA3D552C`: all 7 cards **`COMPLETED`** |

### B. Frontend Production Build
- **`npm --prefix frontend run build`:** **PASSED** (`tsc -b && vite build`, `0` errors, `✓ built in 28.65s`, `dist/assets/index-CMgIRyIZ.js`).

### C. Live Auth & WebSocket Status Note
- Live AI Engine (`http://127.0.0.1:8000`, `PID 55796`) is running with **`MEDORA_AUTH_REQUIRED=true`** (`supabase_strict`, live `ES256` JWKS).
- As confirmed in [MEDORA_LIVE_AUTH_VERIFICATION.md](file:///C:/Users/merwi/OneDrive/Desktop/mediflow/MEDORA_LIVE_AUTH_VERIFICATION.md), unauthenticated requests return `HTTP 401` and unauthenticated WebSockets are rejected before accept. Once `VITE_SUPABASE_ANON_KEY` and real `auth.users` accounts are added, signing in on `/login` authenticates both REST execution-history calls and `/ws/live` automatically (`buildAuthenticatedWsUrl`).
- **On `/agents` without sign-in under strict auth:** the dashboard cleanly displays the friendly notice `"Sign in to load live coordination history."` instead of crashing or showing mock statuses.

### D. Honest Browser Verification Disclosure
- **Browser clicking & visual screenshots were NOT performed** in this run because Chrome DevTools remote debugging is unavailable on this host (`%LOCALAPPDATA%\Google\Chrome\User Data\DevToolsActivePort` does not exist).
- Therefore, pixel-level rendering across screen sizes (mobile/tablet/desktop) and the bottom-dock visual clearance should be visually confirmed once you open `http://localhost:5173/agents` in your browser.
