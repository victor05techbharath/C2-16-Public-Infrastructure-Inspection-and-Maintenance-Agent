# Unified Role-Aware AI Assistant Architecture & Capabilities

## 1. One Assistant Per Authenticated Account

WardSense provides **one docked conversational interface (`<AssistantPanel />` in `frontend/src/common.jsx`)** across all five roles (`public`, `technician`, `employee`, `admin`, `super_admin`).

- The duplicate inline chat panel previously rendered on `AgentLog` (`frontend/src/admin.jsx`) has been removed; `AI Agent` now displays operational AI cycle activity, rule planning trigger (`POST /api/agent/run`), and a button (`Open Unified Assistant`) focusing the single docked drawer.
- Conversation history persists strictly **per authenticated `user_id`** via `GET /api/agent/history` and `DELETE /api/agent/history` (SQLite `chat_history` table; MongoDB per-user `CHAT::<user_id>` documents in `counters` — never exposed to other users and isolated from operational `agent_logs`).

## 2. Server-Enforced Execution Pipeline

Every assistant mutation (both guided wizard actions and Gemini LLM tool calls in `ward/agent.py` and `ward/agent_mongo.py` -> `MongoWorkflowService.run_structured_chat_action`) passes through:

1. Session authentication (`@need()`).
2. Client spoofing rejection (`reject_spoofed_keys` forbids client-supplied `role`, `user_id`, `assignee_id`, `status`, etc.).
3. Role-scoped authorization (`_CHAT_ROLE_PERMISSIONS` / `ROLE_TOOLS`).
4. Explicit confirmation enforcement (`confirm: true`) for sensitive mutations (`update_risk_policy`, `update_team_capacity`, `create_user`, `update_user_status`, `reset_user_password`, `update_settings`).
5. Delegation to authoritative domain repositories (`MongoWorkflowService`, `AreaAssetRepo`, `UserRepo`, `WorkOrderRepo`, `RiskPolicyRepo`, or SQLite `service.*`), updating real database collections + `audit_logs` + dispatching `ward-refresh` to synchronize open UI screens.
6. Explicit failure reporting: refused/failed calls return structured errors (`400`/`403`/`503`) and never append to committed `actions`.

## 3. Role Capability Matrix

| Tool / Guided Workflow | `public` (Citizen) | `technician` | `employee` (Officer) | `admin` | `super_admin` | Confirmation Gate |
|---|:---:|:---:|:---:|:---:|:---:|---|
| `list_ward_assets` / `list_complaints` | Yes | Yes | Yes | Yes | Yes | Read-only |
| `submit_complaint` (*File a Complaint*) | Yes | Yes | Yes | Yes | Yes | Guided review step |
| `list_my_work_orders` | — | Yes | — | — | — | Read-only |
| `get_work_order_detail` | — | Yes | Yes | Yes | Yes | Read-only |
| `update_work_order_progress` (*Update Work Progress*) | — | Yes | Yes | Yes | Yes | Required note |
| `complete_work_order` (*Complete Work Order*) | — | Yes | — | — | — | Mandatory proof photo |
| `list_work_orders` / `get_asset_history` | — | — | Yes | Yes | Yes | Read-only |
| `record_inspection` / `report_failure` / `record_triage` | — | — | Yes | Yes | Yes | Validated inputs |
| `create_or_update_work_order` (*Create Work Order*) | — | — | Yes | Yes | Yes | UI confirm step |
| `schedule_inspection` / `escalate` | — | — | Yes | Yes | Yes | Evidence-checked |
| `verify_work_order` (*Verify Work Order*) | — | — | Yes | Yes | Yes | UI confirm step |
| `assign_team` (*Assign Team*) | — | — | — | Yes | Yes | UI confirm step |
| `register_asset` / `update_asset` | — | — | — | Yes | Yes | UI confirm step |
| `list_teams` / `get_settings` / `get_analytics` / `get_audit_log` | — | — | — | Yes | Yes | Read-only |
| `run_planning_cycle` (*Run Planning Cycle*) | — | — | — | Yes | Yes | UI confirm step |
| `list_users` | — | — | — | Yes | Yes | Read-only |
| `create_user` / `update_user_status` / `reset_user_password` | — | — | — | Yes | Yes | `confirm: true` |
| `update_team_capacity` (*Update Team Capacity*) | — | — | — | Yes | Yes | `confirm: true` |
| `update_settings` | — | — | — | Yes | Yes | `confirm: true` |
| `get_risk_policy` / `list_policy_audit` | — | — | — | — | Yes | Read-only |
| `update_risk_policy` (*Manage Risk Policy*) | — | — | — | — | Yes | `confirm: true` |
