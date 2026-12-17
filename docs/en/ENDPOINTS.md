# Orchestration Center endpoints

[中文](../zh/ENDPOINTS.md) · [Payloads and errors](Orchestration%20Center%20API%20Reference.md) · [Deployment limits](Storage%20and%20Multi-instance.md)

This inventory follows the service OpenAPI. Public operations use external authentication. Browser operations use sessions and enforce roles on management actions. Token issuance, session bootstrap, health and event ingestion have dedicated policies. Legacy paths are for compatibility.

## Public API

| Method | Path |
|---|---|
| `POST` | `/api/v1/auth/logout` |
| `POST` | `/api/v1/auth/token` |
| `POST` | `/api/v1/execution-events` |
| `GET` | `/api/v1/executions` |
| `GET` | `/api/v1/executions/{execution_id}` |
| `GET` | `/api/v1/executions/{execution_id}/events` |
| `POST` | `/api/v1/orchestrate/execute` |
| `GET` | `/api/v1/orchestrate/execute/{psop_id}` |
| `POST` | `/api/v1/orchestrate/intent` |
| `GET` | `/api/v1/orchestrate/psop/{psop_id}` |
| `GET` | `/api/v1/orchestrate/psop/{psop_id}/bpmn` |
| `POST` | `/api/v1/orchestrate/search` |
| `POST` | `/api/v1/orchestrate/sop` |


## Internal browser API

| Method | Path |
|---|---|
| `GET` | `/rest/v1/orchestrate/agent-cards` |
| `PUT` | `/rest/v1/orchestrate/agent-cards/{organization}/{name}` |
| `DELETE` | `/rest/v1/orchestrate/agent-cards/{organization}/{name}` |
| `POST` | `/rest/v1/orchestrate/auth/change-password` |
| `GET` | `/rest/v1/orchestrate/auth/check` |
| `POST` | `/rest/v1/orchestrate/auth/login` |
| `POST` | `/rest/v1/orchestrate/auth/logout` |
| `GET` | `/rest/v1/orchestrate/auth/plugins` |
| `PUT` | `/rest/v1/orchestrate/auth/plugins` |
| `POST` | `/rest/v1/orchestrate/auth/register` |
| `GET` | `/rest/v1/orchestrate/auth/users` |
| `POST` | `/rest/v1/orchestrate/auth/users` |
| `PUT` | `/rest/v1/orchestrate/auth/users/{username}/role` |
| `POST` | `/rest/v1/orchestrate/auth/users/{username}/reset-password` |
| `DELETE` | `/rest/v1/orchestrate/auth/users/{username}` |
| `GET` | `/rest/v1/orchestrate/dispatch` |
| `GET` | `/rest/v1/orchestrate/execute` |
| `GET` | `/rest/v1/orchestrate/execution-records` |
| `DELETE` | `/rest/v1/orchestrate/execution-records/{execution_id}` |
| `GET` | `/rest/v1/orchestrate/execution-records/{execution_id}` |
| `GET` | `/rest/v1/orchestrate/executions/{execution_id}/events` |
| `GET` | `/rest/v1/orchestrate/executions/{execution_id}/stream` |
| `POST` | `/rest/v1/orchestrate/generate-from-intent` |
| `POST` | `/rest/v1/orchestrate/generate-from-preflow` |
| `POST` | `/rest/v1/orchestrate/generate-psop` |
| `POST` | `/rest/v1/orchestrate/parse-pdf` |
| `GET` | `/rest/v1/orchestrate/registry/{resource}` |
| `POST` | `/rest/v1/orchestrate/registry/{resource}` |
| `POST` | `/rest/v1/orchestrate/retrieve-by-intent` |
| `POST` | `/rest/v1/orchestrate/retrieve-topn-by-intent` |
| `GET` | `/rest/v1/orchestrate/role-catalog` |
| `POST` | `/rest/v1/orchestrate/role-execution/execute` |
| `POST` | `/rest/v1/orchestrate/role-execution/preview` |
| `GET` | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` |
| `PUT` | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` |
| `GET` | `/rest/v1/orchestrate/sandbox/verifications` |
| `GET` | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` |
| `DELETE` | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` |
| `GET` | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}/events` |
| `POST` | `/rest/v1/orchestrate/sandbox/{workflow_id}/run` |
| `GET` | `/rest/v1/orchestrate/solution-packages` |
| `GET` | `/rest/v1/orchestrate/solution-packages/{pdf_filename}` |
| `DELETE` | `/rest/v1/orchestrate/solution-packages/{pdf_filename}` |
| `GET` | `/rest/v1/orchestrate/templates` |
| `POST` | `/rest/v1/orchestrate/templates/{template_id}/import` |
| `GET` | `/rest/v1/orchestrate/workflows` |
| `POST` | `/rest/v1/orchestrate/workflows` |
| `GET` | `/rest/v1/orchestrate/workflows/{workflow_id}` |
| `DELETE` | `/rest/v1/orchestrate/workflows/{workflow_id}` |
| `GET` | `/rest/v1/orchestrate/workflows/{workflow_id}/bpmn` |


## Health and compatibility

| Method | Path |
|---|---|
| `GET` | `/agent-cards` |
| `GET` | `/health` |
| `GET` | `/psops` |
| `POST` | `/psops` |
| `GET` | `/psops/{workflow_id}` |
| `DELETE` | `/psops/{workflow_id}` |

`/registry/{resource}` forwards only allowlisted registry operations: reading `agent-cards`, `keys` and card details; administrators can read the management list, review trail, operation logs and health data, and register, publish, reject, unpublish or deprecate cards. Writes with `Sec-Fetch-Site: cross-site` return 403 and non-JSON content types return 415. Unknown resources return 404; non-administrators touching management operations receive 403. The preferences endpoint stores each account's disabled-plugin list and affects presentation only.
