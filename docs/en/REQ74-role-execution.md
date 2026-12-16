# REQ74 role preview and execution contract (v1.0.0)

[中文](../zh/REQ74角色执行预览与执行接口契约.md) · [Technical pilot](Role%20Binding%20Pilot.md) · [Endpoints](ENDPOINTS.md)

Interactive execution requires preview followed by confirmation. Both paths use the same catalog, instance, scope, authorization, skill, priority and override rules. Middleware binds the caller through `bind_resolution_identity`. A caller cannot choose `caller_id`. `ORCH_ROLE_DISPATCH_KEY` authenticates messages without granting execution permission.

- **Shared resolution rules:** preview reuses the full formal resolver (candidate eligibility, authorization, scope, skills, priority and overrides), so both paths cannot drift.
- **Read-only preview:** it creates no business transport, logs in to no agent, calls no model, executes no task, writes no execution record and freezes no formal `execution_id`.
- **Confirmation required:** interactive role execution requires the fresh `resolution_fingerprint` returned by the preview.
- **Identity is not caller-supplied:** a request-level `caller_id` is never trusted; `bind_resolution_identity` binds the authenticated identity.
- **Capability and authentication are separate:** `ORCH_ROLE_DISPATCH_KEY` authenticates message origin but does not enable execution; deployment admission controls role execution, and this version has no "business-authenticated" bypass.

## POST /rest/v1/orchestrate/role-execution/preview

This read-only operation loads a saved template, approved catalog, instance registry and current cards. It does not log in to agents, create business transports, call a model, execute tasks, reserve an execution ID or create an execution record.

`RolePreviewBody` requires `psop_id`. Other fields are optional. Authorized IDs can only narrow the server grant. Task IDs and binding groups map to instance IDs in `task_overrides` and `group_overrides`. Use `error` or `instance_id` for `tie_break`. IDs and digests below are illustrative. Always use the actual preview digest.

```json
{
  "psop_id": "line-diagnosis",
  "scope": "tenant/site/line",
  "authorized_instance_ids": [
    "node-1"
  ],
  "task_overrides": {},
  "group_overrides": {},
  "tie_break": "error"
}
```

The following `data` object represents a successful `RolePreviewResponse`. Only authorized instances are named. Others appear as one `NOT_AUTHORIZED` exclusion with a null instance ID and no endpoint or capability details. A unit can represent a task or a binding group. Resolve `AMBIGUOUS_BINDING` by revising selections and previewing again.

```json
{
  "psop_id": "line-diagnosis",
  "psop_name": "Line diagnosis",
  "template_fingerprint": "a5e304bca5e304bca5e304bca5e304bca5e304bca5e304bca5e304bca5e304bc",
  "catalog_version": "1",
  "config_version": "1",
  "policy_version": "1",
  "execution_scope": "tenant/site/line",
  "caller_id": "operator",
  "units": [
    {
      "unit_id": "task:diagnose",
      "binding_group": null,
      "task_ids": [
        "diagnose"
      ],
      "required_skills": [
        {
          "task_id": "diagnose",
          "role_id": "diagnostic",
          "role_version": "1",
          "skill_id": "check-line"
        }
      ],
      "current_selection": {
        "instance_id": "node-1",
        "agent_name": "Line Agent",
        "priority": 1,
        "selection_reason": "highest_priority"
      },
      "candidates": [
        {
          "instance_id": "node-1",
          "agent_name": "Line Agent",
          "priority": 1
        }
      ],
      "exclusions": []
    }
  ],
  "issues": [],
  "can_execute": true,
  "resolution_fingerprint": "e21a3c706ac246f1e21a3c706ac246f1e21a3c706ac246f1e21a3c706ac246f1",
  "execution_admission": {
    "allowed": true,
    "reasons": []
  }
}
```

## POST /rest/v1/orchestrate/role-execution/execute

Submit the same resolution inputs plus `confirm_fingerprint` (64–128 characters). Optional fields are `user_intent` (defaults to template name or ID), `lang` and `target_agent`. The declared host or unique SelfLoop host takes precedence over fallback targets. The response uses the legacy SSE event stream.

```json
{
  "psop_id": "line-diagnosis",
  "scope": "tenant/site/line",
  "authorized_instance_ids": [
    "node-1"
  ],
  "task_overrides": {},
  "group_overrides": {},
  "tie_break": "error",
  "user_intent": "Check the line",
  "lang": "en",
  "confirm_fingerprint": "e21a3c706ac246f1e21a3c706ac246f1e21a3c706ac246f1e21a3c706ac246f1"
}
```

The server reloads trusted inputs before opening a transport. It records `confirm_fingerprint` and `overrides_applied` with the execution, including rejection or failure. A stale confirmation fails with `RESOLUTION_MISMATCH`.

## Compatibility and catalog

- `GET /rest/v1/orchestrate/execute` and `GET /api/v1/orchestrate/execute/{psop_id}` accept JSON object strings for `task_overrides` and `group_overrides` and a `tie_break` value. These legacy paths do not require interactive confirmation.
- `GET /rest/v1/orchestrate/role-catalog` returns the approved projection from `RoleGenerationContext.projection()`. Membership of `role_id@role_version#skill_id` indicates approval. No `review_status` is exposed. Draft entries never authorize use. The backend catalog gate validates saves against the original catalog.

## Fingerprint and admission

[Snapshot logic](../../orchestrate/core/model/role_execution_snapshot.py) hashes the deterministic snapshot and policy with SHA-256, excluding `execution_id` and `fingerprint` and sorting authorized IDs. Catalog content contributes even without a version change. The template includes `created_at`. Re-preview after changing the catalog, registry, authorization, overrides or saved template.

`PSOP.created_at` is part of the template fingerprint, so the same content saved at different times yields a different digest; tests must reuse the same PSOP object. Because the digest covers catalog content, editing a skill description changes it even when the version string is unchanged. The confirmation flow is preview → user confirmation (optionally re-select and re-preview) → execute with the digest → the server replays the rules and compares the digest; any trusted input change in between (catalog content, catalog, registry, template, authorization set or overrides) causes `RESOLUTION_MISMATCH`.

The shared [admission policy](../../host_agent/role_contract.py) defaults to `disabled` and `production`. Only `role_execution_mode=pilot` with `deployment_environment` set to `technical_pilot`, `development` or `testing` permits execution. Missing or disabled mode yields `MODE_DISABLED`, invalid mode yields `MODE_INVALID`, and other environments yield `ENVIRONMENT_NOT_PERMITTED`.

| Rule | Result |
|---|---|
| `role_execution_mode` missing or `disabled` | Rejected with `MODE_DISABLED` |
| `role_execution_mode` set to anything other than `disabled` or `pilot` | Rejected with `MODE_INVALID` |
| `role_execution_mode=pilot` and `deployment_environment` in {`technical_pilot`, `development`, `testing`} | Allowed |
| Anything else (including `production` or unknown values) | Rejected with `ENVIRONMENT_NOT_PERMITTED` |

[Center resolution](../../orchestrate/runtime/instance_projection.py) rejects unauthorized deployments before resolution on internal, external, ID and intent paths. The [host](../../host_agent/runtime.py) checks admission before verifying dispatch. Preview remains available. `can_execute` requires both a digest and `execution_admission.allowed`.

| Code | Meaning |
|---|---|
| `ROLE_EXECUTION_NOT_ENABLED` / `ROLE_EXECUTION_NOT_ADMITTED` | Admission failed at center or host respectively |
| `RESOLUTION_MISMATCH` / `RESOLUTION_INPUT_INVALID` | Confirmation changed or inputs exceed allowed limits |
| `AMBIGUOUS_BINDING` / `INVALID_OVERRIDE` | Priority tie under `error` or invalid manual selection |
| `INSTANCE_SNAPSHOT_MISMATCH` | Duplicate instance identity or conflicting card snapshot |
| `INVALID_ROLE_SKILL` / `CATALOG_VERSION_UNAVAILABLE` | Invalid reference or unavailable catalog |
| `NOT_AUTHORIZED` | Aggregated exclusion from preview |

## Designer and tests

`streamRoleExecution` in `workflow-designer/src/service/roleStream.js` uses fetch POST and AbortController and ignores heartbeats. `RolePreviewPanel.jsx` refreshes the preview after manual selection or reset. `orchestrate:workflow-saved` invalidates the preview. Missing or stale digests and blocked admission disable confirmation. The panel shows `execution.preview_admission_blocked` when closed.

The preview panel exposes `role-preview-panel`, `role-preview-unit`, `role-preview-issues`, `role-preview-candidate`, `role-preview-reset`, `role-preview-admission` and `role-execute-button` as `data-testid` values. Candidate selection re-previews with overrides and refreshes the digest; reset clears the current unit override. Manual overrides require a fresh preview before confirmation.

Run `python -m pytest tests/test_role_contracts.py tests/test_role_contract_candidates.py tests/test_role_preview.py tests/test_exec_engine_resolution.py tests/test_execution_workflow_binding.py tests/test_role_execution_api.py tests/test_role_admission.py tests/test_host_role_snapshot.py tests/test_role_dispatch_closed_loop.py`.
