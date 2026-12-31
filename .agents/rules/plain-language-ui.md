# Permanent Rule: Plain-Language Hospital Staff UI (MEDORA AI)

These wording and presentation rules are **permanent** for this repository. Every future edit, bug fix, or feature change MUST strictly preserve them in ordinary Hospital Staff View (`!isAdminView`). Do NOT revert, overwrite, or leak technical terminology into normal user views.

## 1. Forbidden Terms in Staff View (`!isAdminView`)
Never render any of these words/patterns to ordinary users, hospital staff, or emergency coordinators (keep technical diagnostics strictly inside `isAdminView` branches):
- `XGBoost`, `LangGraph`, `OR-Tools`, `CP-SAT`
- `Model Inference`, `Feature Hash`, `API execution`, `ML Pipeline`
- `Multi-Agent Orchestrator`, `Total Score`, `Execution Trace`, `Backend Status`
- Raw scoring formulas (e.g., `total_score=0.8858 = 0.45*...`)
- Raw JSON payloads, `HTTP 4xx/5xx` error strings, `WinError`, stack traces, millisecond timings, or internal IDs/codes (`UPPER_SNAKE_CASE`)

Use plain alternatives via `frontend/src/lib/labels.ts`:
- `Expected Hospital Demand`
- `Coordination Process`
- `Best Hospital Selection`
- `Generate Predictions`
- `Recommendation Match` (displayed as `XX%`, not raw 4-decimal scores)
- `Hospital Recommendation`
- `Service Status`
- `Case Reference`
- `Processing Details`

## 2. Canonical 7 Stage Names & Descriptions (Never Rename or Fabricate)
Always use these exact 7 names across frontend labels AND `ai_engine_api/execution_store.py` (`AGENT_META`):
1. **Emergency Assessment** — Checks patient details, urgency level, and required care.
2. **Hospital Information** — Reviews open hospitals, available beds, and expected demand.
3. **Hospital Recommendation** — Matches patient needs, open beds, and distance to suggest hospitals.
4. **Best Hospital Selection** — Selects the best option while checking shared beds and staff.
5. **Coordination Process** — Guides every step of the case and pauses for staff approval.
6. **Approval Required** — Waits for an authorized team member to approve or reject.
7. **Find Another Hospital** — Checks for changes and prepares a backup hospital when needed.

## 3. Canonical Status Messages
- `Running` → `Processing`
- `Completed` → `Completed Successfully`
- `Interrupted` → `Paused for Approval`
- `Awaiting Human Approval` → `Waiting for Approval`
- `No Replanning Required` → `No Hospital Change Needed`
- `Replanning Triggered` → `Alternative Hospital Found`
- `Failed` → `Unable to Complete`
- Never mark an unexecuted stage as completed (`Not Executed` / `Not Started`).

## 4. Prediction & Recommendation Clarity
- Clearly separate **Current Available Beds** from advisory future estimates (**Expected General Bed Usage**, **Expected ICU Bed Usage**, **Expected Emergency Demand**, **Estimated Future Bed Availability**, **Hospital Demand Level**).
- Never describe predictions as guaranteed availability.
- Always explain hospital recommendations in plain sentences via `friendlyRecommendationReason()`, never raw formula strings.
- Route user-facing backend errors and timeline events through `friendlyError()` / `friendlyEventMessage()` when `!isAdminView`.

## 5. Technical Details Isolation
- Keep all technical diagnostics, raw JSON, hashes, solver statuses, model metrics, and internal traces strictly inside **Admin View** (`isAdminView`).
- Do NOT modify ML `.joblib` artifacts, inference calculations, LangGraph workflow logic, OR-Tools optimization, RBAC, or database schemas when applying UI language changes.
