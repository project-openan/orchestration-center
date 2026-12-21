<!--
Copyright (c) 2026 Huawei Technologies Co., Ltd.
All Rights Reserved.

SPDX-License-Identifier: Apache-2.0

   Licensed under the Apache License, Version 2.0 (the "License"); you may
   not use this file except in compliance with the License. You may obtain
   a copy of the License at

        http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
   WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
   License for the specific language governing permissions and limitations
   under the License.
-->

# Orchestration Center API Reference

> 中文版本：[中文](../zh/%E7%BC%96%E6%8E%92%E4%B8%AD%E5%BF%83API%E5%8F%82%E8%80%83.md)

## Before You Begin

### Introduction

  Orchestration Center is a visual orchestration platform for multi-agent collaboration, providing the following RESTful API endpoints for external system integration:

  - **SOP Orchestration**: Upload PDF/TXT/MD files or submit natural language SOP steps to automatically generate a PSOP workflow.
  - **Intent Orchestration**: Submit natural language task intent and let the LLM autonomously plan and generate a PSOP workflow.
  - **Search Workflow**: Submit natural language intent to match existing workflows in the platform, returning the most relevant TopN workflows (including ID, name, description, etc.).
  - **Search and Execute by Intent**: Submit a task description to select an existing workflow and execute it via SSE. No match does not trigger generation; the center reports an SSE `error` and does not forward the raw intent.
  - **Execute Specific Workflow**: Start execution based on a known PSOP ID, with real-time execution progress and results pushed via SSE.
  - **Query Execution Result**: Get detailed information about a workflow execution record by execution ID.

Public integration endpoints use **`/api/v1`**. Internal browser/sandbox endpoints use **`/rest/v1/orchestrate`**; their complete paths must not be prefixed with `/api/v1`. The [endpoint inventory](ENDPOINTS.md) is checked against the service OpenAPI; this reference covers contracts, fields and examples for the main operations.

### Response Format

  Most business endpoints (except SSE streaming endpoints) return the unified JSON structure below. Exceptions: `POST /api/v1/auth/token` returns a bare `access_token` object, `POST /api/v1/auth/logout` returns `{"revoked":true}`, the execution-event ingestion route `/api/v1/execution-events` returns a bare acknowledgement object (errors use `application/problem+json`), execution-event paging returns `{events,next_cursor}`, `GET /health` returns `{"status":"ok"}`, and BPMN endpoints return `application/xml`.

  | Parameter | Type    | Description                                      |
  |-----------|---------|--------------------------------------------------|
  | code      | integer | HTTP status code. 200 = success, 201 = created   |
  | message   | string  | Response message description                     |
  | status    | string  | Response status. `"success"` for success         |
  | data      | object  | Response data. See each endpoint for details     |

  Error responses have a unified format (consistent with success responses):

  | Parameter | Type    | Description                                        |
  |-----------|---------|----------------------------------------------------|
  | code      | integer | HTTP status code (e.g. 400, 404, 422, 500)         |
  | message   | string or object | Error description; role generation uses `{code, message}` |
  | status    | string  | `"error"`                                          |
  | data      | object  | `null`                                             |

### Constraints and Limitations

- Business endpoints configure concurrency control (Semaphore) and moving-window rate limiting (MovingWindowRateLimiter) per route. See each endpoint's constraints for details.
- Rate-limit and concurrency keys live in `etc/conf/server.properties`: rate limits use `flowcontrol.ratelimit.<op>`, and internal-route concurrency semaphores use `flowcontrol.parallelism.<op>`. The external `/api/v1` SOP, intent and execute semaphores currently reuse `flowcontrol.ratelimit.plan`, `flowcontrol.ratelimit.generate_psop` and `flowcontrol.ratelimit.start_process_stream` respectively. See that file for defaults.
- Rate-limited endpoints return HTTP 429 when the limit is exceeded; request-model/parameter validation failures return HTTP 422 (individual endpoints may explicitly use 400 or document 500 for specific inputs); server errors not listed in an endpoint's table return HTTP 500.
- Instance-mode SOP, intent and execute endpoints may return 404 when the registry has no available Agents and 503 when the registry is unavailable; execute may return these statuses before establishing the SSE stream.
- The default service port is **5001**.

### Authentication

Internal and public APIs share account authentication by default, with two account sources:

- **Database mode (PostgreSQL/MySQL)**: Users are stored in the database with versioned password hashes. User management is available; self-registration is disabled by default and requires `auth.register.enabled=true`.
- **File mode**: A single password is configured via `access_password` in `server.conf`. Username is `admin` only.

Authentication is mandatory in HTTP and HTTPS modes. File mode needs a password hash; an empty SQL user store needs `OC_ADMIN_INITIAL_PASSWORD` or `admin_initial_password_file` for first boot. Missing configuration rejects startup; account-backend failure returns 503 rather than allowing anonymous requests. The `admin` created by the first-boot SQL bootstrap must complete the initial password change in the UI and log in again before obtaining a public API token; file mode has no forced initial password change.

**Login:**
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<plaintext_password>"}'
```
The password is sent in the login request body (use HTTPS for confidentiality in production) and
hashed server-side. On success the session token is set as an `HttpOnly` cookie; the response body
does not contain the token itself. SQL mode adds `must_change_password` when a user store exists;
file mode omits it:
```json
{"code": 200, "data": {"auth_required": true, "expires_in": 43200, "username": "admin", "role": "admin", "must_change_password": false}}
```

**Authenticated request** (the browser attaches the session cookie automatically; non-browser
clients may use the header instead):
```bash
curl -H "Authorization: Bearer <token>" https://127.0.0.1:5001/rest/v1/orchestrate/workflows
```

SSE endpoints (`EventSource`) authenticate with the same session cookie, which the browser sends
automatically. There is no query-parameter token.

Registration (PostgreSQL/MySQL mode with `auth.register.enabled=true` only):
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username":"newuser","password":"<plaintext_password>"}'
```

User administration (admin session required; PostgreSQL/MySQL mode only):
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/users \
  -H "Authorization: Bearer <admin_token>" -H "Content-Type: application/json" \
  -d '{"username":"operator","password":"<plaintext_password>","role":"user","must_change_password":true}'

curl -X PUT https://127.0.0.1:5001/rest/v1/orchestrate/auth/users/operator/role \
  -H "Authorization: Bearer <admin_token>" -H "Content-Type: application/json" \
  -d '{"role":"admin"}'

curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/users/operator/reset-password \
  -H "Authorization: Bearer <admin_token>" -H "Content-Type: application/json" \
  -d '{"new_password":"<new_plaintext_password>"}'
```
`POST /auth/users` returns 201, 409 for a duplicate username and 400 for an invalid username or password. `PUT .../role` accepts `user` or `admin`; `POST .../reset-password` clears any pending forced-change flag. Both mutations revoke all sessions of the target user. The `admin` account cannot be deleted, have its role changed, or have its password reset through these endpoints (403); use `/auth/change-password` for its own password.

Read-only guest browsing (opt-in via `auth.guest.allowed=true`): `/auth/check` reports `guest_allowed: true`. Unauthenticated `GET`/`HEAD` requests to read-only internal paths are served with the guest role; writes and the `/rest/v1/orchestrate/execute` and `/dispatch` actions still need a session. Admin-only routes reject the guest role, and the external `/api/v1/*` API is not opened to guests.

**Programmatic login (same account, default `external.auth.mode=auto/user`):**

```bash
curl -X POST https://127.0.0.1:5001/api/v1/auth/token \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<plaintext_password>"}'
```

Successful response (no session cookie; `Cache-Control: no-store`):

```json
{"access_token":"<token>","token_type":"Bearer","expires_in":43200}
```

Pass `Authorization: Bearer <token>` to public `/api/v1/*` requests. Cookie-only
and query-token requests are rejected. POST `/api/v1/auth/logout` with that header
revokes only that token. Password changes/account deletion revoke all sessions;
tokens also expire by TTL. SQL-mode sessions live in the shared database, so they
survive restarts and work across replicas; file-mode sessions are lost on process
restart. Initial forced password changes must be completed via web login before
API token issuance. Both login channels share per-IP rate limits. This is not an
OAuth2 authorization server.
Gateway URLs add `/api/orchestrate` before these paths and preserve the caller's
Bearer; a proxy certificate is not the caller's identity.

Account authentication is identical on HTTP and HTTPS. `verify_client=true`
additionally requires a TLS client certificate; `verify=False` at the caller does
not bypass authentication. Explicit legacy `bearer`/`mtls`/`custom` modes for direct
integrations are described in [transport configuration](../transport-runtime.md).

---

## 1. SOP Orchestration Interface

- Typical Scenario

     A user has a solution package document (PDF/TXT/MD format), or directly inputs natural language SOP step descriptions, and needs to automatically generate a multi-agent collaboration PSOP workflow.

- Description

     Accepts PDF/TXT/MD files (PDF selects "5. Interaction Flow", also accepting numbering variants such as "6. Interaction Flow"; TXT/MD reads the full content) or JSON-formatted SOP step text, and combines them with the available Agent list to generate a PSOP workflow via LLM, which is then automatically saved.

- Interface Constraints

  - File upload mode: Only supports PDF, TXT, and MD formats. Filenames must match `^[\w\-. ]{1,128}\.(pdf|txt|md)$`.
  - Maximum file size: 100 MB.
  - PDF files must start with `%PDF-` (magic bytes validation).
  - Rate limit identifier: `sop_orchestrate`; the rate uses `flowcontrol.ratelimit.plan`.
  - The per-instance concurrency semaphore currently reuses the same `flowcontrol.ratelimit.plan` key (`etc/conf/server.properties`; code default 10).

- Method

    POST

- URI

    `/api/v1/orchestrate/sop`

- Request Parameters

    **Mode A: File Upload (multipart/form-data)**

    | Parameter | Required | Type   | Range              | Default | Description                    |
    |-----------|----------|--------|--------------------|---------|--------------------------------|
    | file      | Yes      | file   | PDF/TXT/MD file    | -       | Solution package file to parse |
    | name      | No       | string | -                  | -       | Optional workflow name         |
    | binding | No | string | `instance` or `role` | `instance` | Generation mode |
    | catalog_version | No | string | Exact release | - | Only valid with `binding=role` |

    **Mode B: JSON Request Body (application/json)**

    | Parameter   | Required | Type   | Range | Default | Description                                    |
    |-------------|----------|--------|-------|---------|------------------------------------------------|
    | sop_content | Yes      | string | -     | -       | Natural language SOP steps (Markdown)           |
    | name        | No       | string | -     | -       | Optional workflow name                         |
    | binding | No | string | `instance` or `role` | `instance` | Generation mode |
    | catalog_version | No | string | Exact release | - | Only valid with `binding=role` |

    > Choose one mode with `Content-Type`. Multipart requests require a `file` upload. A form field named `sop_content` cannot replace it. JSON requests require `sop_content`.

- Request Example

    **File Upload:**

    ```http
    POST /api/v1/orchestrate/sop HTTP/1.1
    Host: your-host:5001
    Content-Type: multipart/form-data; boundary=----WebKitFormBoundary
    Authorization: Bearer <account-token>

    ------WebKitFormBoundary
    Content-Disposition: form-data; name="file"; filename="solution.pdf"
    Content-Type: application/pdf

    [PDF file binary data]
    ------WebKitFormBoundary
    Content-Disposition: form-data; name="name"

    My Workflow
    ------WebKitFormBoundary--
    ```

    **JSON Request Body:**

    ```http
    POST /api/v1/orchestrate/sop HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "sop_content": "## Energy Saving Process\n1. Collect device status data\n2. Analyze energy consumption baseline\n3. Execute energy saving strategy",
        "name": "Energy Saving Assessment"
    }
    ```

- Response Parameters

    | Parameter | Type    | Description                                  |
    |-----------|---------|----------------------------------------------|
    | code      | integer | 201 indicates successful creation            |
    | message   | string  | Always `"PSOP generated and saved"`          |
    | status    | string  | `"success"`                                  |
    | data      | object  | The complete generated PSOP workflow object  |

    **PSOP Object Structure (data field)**: See [Appendix A: PSOP Data Structure](#appendix-a-psop-data-structure).

- Response Example

    The example uses `...` to omit nested content.

    ```text
    {
        "code": 201,
        "message": "PSOP generated and saved",
        "status": "success",
        "data": {
            "id": "a1b2c3d4-...",
            "name": "Energy Saving Assessment",
            "description": "Energy saving workflow generated based on SOP",
            "created_at": "2026-05-22T10:30:00.123456",
            "steps": [ ... ],
            "related_preflow": "preflow-uuid-...",
            "user_intent": "First 200 characters of the user's original SOP step text",
            "tags": []
        }
    }
    ```

- Error Codes

    | Status Code | Description                                                       |
    |-------------|-------------------------------------------------------------------|
    | 400         | Missing multipart `file`, invalid filename, invalid PDF format, empty SOP content, chapter parsing failure |
    | 413         | File exceeds 100 MB                                               |
    | 422         | Invalid generation options, missing or mistyped `sop_content`, or field length exceeded                  |
    | 500         | Internal error during PDF parsing                                 |
    | 503         | Concurrency limit reached, server busy                            |
For JSON requests, validate generation options first (422), then reject empty or whitespace-only content (400), then validate remaining SOP fields (422).

---

## 2. Intent Orchestration Interface

- Typical Scenario

    A user has only a high-level business intent description (e.g. "Help me perform a network-wide energy saving optimization") without needing to provide specific steps; the LLM autonomously plans and generates the workflow.

- Description

    Accepts natural language task intent, combines it with the available Agent list, and lets the LLM autonomously plan and generate a PSOP workflow, which is automatically saved.

- Interface Constraints

  - Rate limit identifier: `intent_orchestrate`; the rate uses `flowcontrol.ratelimit.generate_psop`.
  - The per-instance concurrency semaphore currently reuses the same `flowcontrol.ratelimit.generate_psop` key (code default 10).

- Method

    POST

- URI

    `/api/v1/orchestrate/intent`

- Request Parameters

    JSON Request Body (application/json):

    | Parameter | Required | Type   | Range | Default | Description                    |
    |-----------|----------|--------|-------|---------|--------------------------------|
    | intent    | Yes      | string | -     | -       | Natural language task intent   |
    | name      | No       | string | -     | -       | Optional workflow name         |
    | binding | No | string | `instance` or `role` | `instance` | Generation mode |
    | catalog_version | No | string | Exact release | - | Only valid with `binding=role` |

- Request Example

    ```http
    POST /api/v1/orchestrate/intent HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "intent": "Help me perform a network-wide energy saving optimization",
        "name": "Network-Wide Energy Saving Optimization"
    }
    ```

- Response Parameters

    | Parameter | Type    | Description                                  |
    |-----------|---------|----------------------------------------------|
    | code      | integer | 201 indicates successful creation            |
    | message   | string  | Always `"PSOP generated and saved"`          |
    | status    | string  | `"success"`                                  |
    | data      | object  | The complete generated PSOP workflow object  |

- Response Example

    The example uses `...` to omit nested content.

    ```text
    {
        "code": 201,
        "message": "PSOP generated and saved",
        "status": "success",
        "data": {
            "id": "e5f6g7h8-...",
            "name": "Network-Wide Energy Saving Optimization",
            "description": null,
            "created_at": "2026-05-22T10:31:00.123456",
            "steps": [ ... ],
            "tags": ["Energy Saving", "Network-Wide"]
        }
    }
    ```

- Error Codes

    | Status Code | Description                                                  |
    |-------------|--------------------------------------------------------------|
    | 404         | No available Agents                                          |
    | 422         | `intent` field empty or missing (Pydantic validation, min_length=1) |
    | 503         | Concurrency limit reached, server busy                       |

---

### Role generation contract for sections 1 and 2

`binding=role` uses approved role/skill definitions and does not require any
registered instances. `catalog_version` selects an exact configured release;
omitting it selects the currently configured file for this new request only.
No directory or instance fallback is performed. Explicit model conflicts,
missing/duplicated actions and changed task identities fail validation.
Generation and save validation share a fixed request snapshot; directory
content changes before save cause a failed request rather than degraded success.

For example, an intent request may contain:

```json
{"intent":"Analyze the service","binding":"role","catalog_version":"approved-release-v1"}
```

For SOP files, send the same options as multipart form fields. For SOP JSON,
send them beside `sop_content`. Successful role PSOPs include `catalog_version`
and task-level `binding`, `agent` (role ID), `role_version`, `skill` (skill ID)
and `task_id`. Existing mixed role/instance templates can still be saved and
executed, while new role generation produces role tasks only.

Validation responses use HTTP 422 with a structured `message` in the normal
envelope, for example:

```json
{"code":422,"status":"error","message":{"code":"INVALID_ROLE_SKILL","message":"Model selected an unapproved role/version/skill reference"},"data":null}
```

Generation codes are `CATALOG_VERSION_UNAVAILABLE`, `NO_APPROVED_ROLE_SKILL`,
`INVALID_ROLE_SKILL` and `INVALID_GENERATED_WORKFLOW`. Invalid mode/version
parameter combinations also return 422. Model/service failures remain server
errors (500); they are not reported as generated-content validation failures.
See [Role Binding Pilot](Role%20Binding%20Pilot.md) for configuration and limits.

## 3. Search Workflow Interface

- Typical Scenario

    A user knows the task intent and wants to first check whether a matching existing PSOP workflow exists in the platform, then decide whether to execute it directly or generate a new one. Suitable for a "search first, then use" calling pattern.

- Description

    Accepts natural language intent, performs LLM semantic matching against saved PSOP workflows in the platform, and returns a list of the most relevant TopN result summaries (including workflow ID, name, description, tags, etc.) for the caller to select or proceed with further operations.

- Interface Constraints

  - Rate limit identifier: `retrieve_by_intent`; the rate uses `flowcontrol.ratelimit.retrieve_psop`.

- Method

    POST

- URI

    `/api/v1/orchestrate/search`

- Request Parameters

    JSON Request Body (application/json):

    | Parameter | Required | Type    | Range      | Default | Description                                                     |
    |-----------|----------|---------|------------|---------|-----------------------------------------------------------------|
    | intent    | Yes      | string  | -          | -       | Natural language intent description for semantic matching       |
    | top_n     | No       | integer | 1 ~ 20     | 5       | Maximum number of results returned, sorted by relevance descending |

- Request Example

    ```http
    POST /api/v1/orchestrate/search HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "intent": "Help me perform a network fault root cause analysis",
        "top_n": 3
    }
    ```

- Response Parameters

    | Parameter | Type   | Description                                              |
    |-----------|--------|----------------------------------------------------------|
    | code      | integer | 200 indicates success                                   |
    | message   | string | e.g. `"Found 3 matching workflow(s)"`                    |
    | status    | string | `"success"`                                             |
    | data      | array  | List of matching workflow summaries, sorted by relevance descending |

    **Structure of each data array element (WorkflowSearchResult):**

    | Parameter        | Type             | Description                                                  |
    |------------------|------------------|--------------------------------------------------------------|
    | workflow_id      | string (UUID)    | Unique workflow identifier, usable for subsequent execution  |
    | workflow_type    | string           | Workflow type, always `"psop"`                               |
    | name             | string           | Workflow name                                                |
    | description      | string \| null   | Brief workflow description                                   |
    | tags             | array[string]    | Tag list                                                     |
    | source           | string \| null   | Creation method: `graph_editor`, `ai_intent`, `solution_package` or `template` |
    | creator          | string \| null   | Creator username, or the system import marker                |
    | created_at       | string (ISO8601) | Creation timestamp                                           |
    | score            | float            | Relevance score (0~1), higher value = better match           |
    | user_intent      | string \| null   | Original user intent when this workflow was generated        |
    | related_preflow  | string \| null   | Associated PreFlow ID                                        |
    | tasks_summary    | string \| null   | Concise summary of steps/tasks                               |
    | binding          | string \| null   | Generation binding: `role` or `instance`; null for legacy records |

- Response Example

    ```json
    {
        "code": 200,
        "message": "Found 3 matching workflow(s)",
        "status": "success",
        "data": [
            {
                "workflow_id": "a1b2c3d4-...",
                "workflow_type": "psop",
                "name": "Network Fault Root Cause Analysis",
                "description": "Automated network fault localization and root cause analysis workflow",
                "tags": ["Network", "Fault", "Diagnosis"],
                "source": "ai_intent",
                "creator": "admin",
                "created_at": "2026-05-20T09:15:00.000000",
                "score": 0.92,
                "user_intent": "Help me analyze network outage causes",
                "related_preflow": null,
                "tasks_summary": "Collect alarms -> locate root cause -> report",
                "binding": "instance"
            },
            {
                "workflow_id": "e5f6g7h8-...",
                "workflow_type": "psop",
                "name": "SPN Fault Handling",
                "description": "SPN device fault detection and recovery process",
                "tags": ["SPN", "Fault", "Recovery"],
                "source": "solution_package",
                "creator": "系统",
                "created_at": "2026-05-18T14:30:00.000000",
                "score": 0.87,
                "user_intent": "SPN fault localization and handling",
                "related_preflow": null,
                "tasks_summary": "Detect SPN fault -> restore service",
                "binding": "role"
            }
        ]
    }
    ```

- Error Codes

    | Status Code | Description                |
    |-------------|----------------------------|
    | 500         | LLM search call failed     |

---

## 3.5 Get Workflow Details

- Typical Scenario

   After obtaining a workflow ID via the search interface, retrieve the full details of that workflow.

- Description

   Get the complete workflow definition by PSOP ID. Returns all steps, subtasks, jump conditions (next condition), and other details.

- Interface Constraints

  - Rate limit identifier: `get_workflow`; the rate uses `flowcontrol.ratelimit.one_psop`.

- Method

   GET

- URI

   `/api/v1/orchestrate/psop/{psop_id}`

- Request Parameters

   | Parameter | Type   | Required | Location | Description                |
   |-----------|--------|----------|----------|----------------------------|
   | psop_id   | string | Yes      | path     | PSOP workflow unique identifier |
   | revision  | string | No       | query    | Exact snapshot revision (64 hex characters); read from the archive when execution observation is enabled, and otherwise still required to match the current content revision or return 404 |

- Request Example

   ```http
   GET /api/v1/orchestrate/psop/06cb53d9-de27-4adf-9898-2eae5afcf888
   ```

- Response Parameters (data field)

   See [PSOP Data Structure](#appendix-a-psop-data-structure).

   With `revision` and execution observation enabled, the response is that revision's definition and metadata (including `revision`; an authorized identity may also receive `execution_reporting_source`), or 404 when not found. When execution observation is disabled, `revision` must equal the current PSOP content revision (`psop_revision`) or the request returns 404; a matching value returns the current definition with `revision`. See section 9.

- Error Codes

   | Status Code | Description                     |
   |-------------|---------------------------------|
   | 404         | Workflow with the specified ID (or revision) not found |
   | 422         | `revision` is not a 64-character hexadecimal string |
   | 500         | Internal server error           |

---

## 3.6 Get Workflow in BPMN Format

- Typical Scenario

   When an existing workflow in the orchestration center must be imported into standard BPMN tooling (Camunda Modeler, bpmn.io, ...) for viewing or further modeling, fetch its BPMN 2.0 representation by ID.

- Description

   Queries the workflow by PSOP ID. Internally the PSOP is first retrieved through the same query path as section 3.5, then converted server-side into BPMN 2.0 XML (`orchestrate.core.bpmn_converter`); BPMN has no storage of its own. Mapping rules: each PSOP step becomes a `bpmn:task` (subtask agent/skill recorded in `documentation`), `next` jumps become `sequenceFlow` elements, multi-branch jumps get an exclusive gateway, and jump conditions become `conditionExpression` elements. The document includes a `BPMNDiagram` DI section so viewers can render it directly.

- Interface Constraints

  - Rate limit identifier: `get_workflow`; the rate uses `flowcontrol.ratelimit.one_psop`.
   - The response is `application/xml` (a BPMN 2.0 document), not the JSON envelope of section 1.3.

- Method

   GET

- URI

   `/api/v1/orchestrate/psop/{psop_id}/bpmn`

- Request Parameters

   | Parameter | Type   | Required | Location | Description                |
   |-----------|--------|----------|----------|----------------------------|
   | psop_id   | string | Yes      | path     | PSOP workflow unique identifier |

- Request Example

   ```http
   GET /api/v1/orchestrate/psop/06cb53d9-de27-4adf-9898-2eae5afcf888/bpmn
   ```

- Response Parameters

   The response body is the BPMN 2.0 XML document itself (`bpmn:definitions` root with `bpmn:process` and `bpmndi:BPMNDiagram`); `Content-Disposition` carries a suggested file name (ASCII fallback plus RFC 5987 `filename*=UTF-8''`, supporting Chinese workflow names).

- Error Codes

   | Status Code | Description                     |
   |-------------|---------------------------------|
   | 404         | Workflow with the specified ID not found |
   | 500         | Conversion or internal server error |

---

### SSE Event Contract

Execution endpoints return `text/event-stream`. Parse JSON from `data:` frames; ignore blank lines and heartbeat comments such as `: heartbeat`. The relay preserves SDK payloads rather than normalizing every frame to one schema. Most frames use `type`/`data`/`timestamp`; early errors can carry a top-level `message`. Fields are event-specific and optional unless defined by the producing SDK.

| Event family | Meaning and consumer guidance |
| --- | --- |
| `start` | Search/load/dispatch phase; may occur multiple times. Inspect `data.phase` when present. |
| `psop_update` | Workflow snapshot in `data.psop`; tolerate object or serialized JSON. Tasks are identified by step name and subtask index. The center marks a task `running` before forwarding `task_request`, then applies `task_status_changed`. Workflow cancellation marks only running tasks `cancelled`. |
| SDK events | Task, step, agent, routing, negotiation, notification and authorization events are passed through; the set is not a closed list of eleven events. Ignore/log unknown types safely. |
| `step_failed` | Only the step named by `data.step` has failed. Keep consuming sibling results until the execution outcome arrives. |
| `complete`, `error`, `cancelled` | Execution outcomes. Cancellation is not successful completion. Error text may be in data or top-level message. |

There is no center-generated `init` event and no guaranteed named `event: close` or JSON `close` frame. Detect transport EOF; EOF without a terminal outcome must not be interpreted as success. Heartbeats mean the connection is active, not that execution succeeded. This is a task execution stream, not the independent, task-state-agnostic Notification-T subscription.

`step_failed` is not a terminal execution event: that step is marked `failed` in `execution_history` (with `error`/`error_code` when provided), sibling steps in the same batch still finish and keep their results, and the overall outcome is the final terminal event.

The execution record retains a bounded tail of events (currently 1000) and prepends an `events_truncated` sentinel event with `data.dropped` when earlier frames were discarded (1000 retained events plus that marker). The relay builds `execution_history` from step events (`step`, `tasks`, `status`; failed steps include `error`/`error_code`), but this is not a complete replay and history may be incomplete when the event queue overflows or events are truncated.

### Parsing Example (Python)

Set `OC_TOKEN` from the account login response, and `PSOP_ID` to an existing workflow ID. The example uses local HTTP; for HTTPS set `OC_BASE_URL` and trust a deployment CA via `REQUESTS_CA_BUNDLE`. If the listener requires mTLS, additionally supply your client certificate/key. Do not disable TLS verification in production.

```python
import json
import os
from urllib.parse import quote
import requests

base = os.environ.get("OC_BASE_URL", "http://127.0.0.1:5001").rstrip("/")
psop_id = quote(os.environ["PSOP_ID"], safe="")
terminal = False
with requests.get(
    f"{base}/api/v1/orchestrate/execute/{psop_id}?lang=zh",
    headers={"Authorization": f"Bearer {os.environ['OC_TOKEN']}"},
    stream=True,
    timeout=(10, 60),  # read idle timeout; center heartbeats normally arrive every 15s
) as response:
    response.raise_for_status()
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        event = json.loads(line[5:].strip())
        kind = event.get("type")
        print(kind)  # Avoid printing sensitive payloads in shared logs.
        if kind in {"complete", "error", "cancelled"}:
            terminal = True
            break
if not terminal:
    raise RuntimeError("Execution stream ended without a terminal outcome")
```

## 4. Search and Execute by Intent Interface

- Typical Scenario

    The workflow library already contains usable workflows, and the caller supplies only a task description for automatic selection and execution. To review the selection first, search and then execute by ID.

- Description

    Searches existing PSOPs and dispatches the selected ID and snapshot to the Host Agent. This endpoint does not generate or save a new workflow. When the center finds no match, it neither generates a workflow nor forwards the raw intent; it reports `No matching workflow found` through SSE `error` and records failure, not successful `complete`. Only the internal `/dispatch` compatibility route forwards a raw intent to the Host. For a new workflow, call `POST /api/v1/orchestrate/intent` to generate and save it first; on success read `data.id` and call `GET /api/v1/orchestrate/execute/{psop_id}`. Do not unconditionally retry the execution endpoint after a no-match error.

- Interface Constraints

  - Rate limit identifier: `ext_execute_auto`; the rate uses `flowcontrol.ratelimit.start_process_stream`.
  - The per-instance concurrency semaphore currently reuses the same `flowcontrol.ratelimit.start_process_stream` key (code default 50).
  - Response is an SSE streaming connection. Ensure the client supports long-lived connections of type `text/event-stream`.

- Method

    POST

- URI

    `/api/v1/orchestrate/execute`

- Request Parameters

    JSON Request Body (application/json):

    | Parameter | Required | Type   | Range | Default | Description                                                         |
    |-----------|----------|--------|-------|---------|---------------------------------------------------------------------|
    | task      | Yes      | string | 1–10000 characters | - | Task description to select an existing workflow; does not trigger generation |
    | name      | No       | string | At most 256 characters | - | Deprecated compatibility input; accepted but ignored. Name new workflows through the intent orchestration endpoint |
    | scope | No | string | At most 512 characters | - | Role resolution scope `tenant/site/business_object` |
    | authorized_instances | No | array[string] | Subset of server-authorized instances | - | Narrows the server-authorized set; an empty list means none |
    | task_overrides | No | object | `task_id → instance_id` | - | Manual role re-selection |
    | group_overrides | No | object | `binding_group → instance_id` | - | Manual binding-group re-selection |
    | tie_break | No | string | `error` or `instance_id` | `error` | Policy for equal-priority candidates |
    | caller_id | No | string | At most 256 characters | - | Deprecated compatibility input; ignored. Authenticated identity is recorded |

    Optional query parameters: `target_agent` overrides the default Host Agent name; `lang` selects response language `zh`/`en`.

    > In cluster mode (`deployment_mode=cluster`), an initial submission also requires the `Idempotency-Key` header or a non-secret `request_key` query parameter; otherwise it returns HTTP 428. Resume an accepted subscription with `Last-Event-ID: job_id:seq`; an invalid cursor returns 400. Disconnecting does not cancel execution. See [Storage and Multi-instance](Storage%20and%20Multi-instance.md).

    > In the current implementation `tie_break` is accepted as a string and only `error` or `instance_id` is valid; any other value fails during resolution as HTTP 500 rather than request-validation 422. Callers must send only those two values.

- Request Example

    ```http
    POST /api/v1/orchestrate/execute HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "task": "Help me perform a network fault root cause analysis"
    }
    ```

- Response Format (SSE Event Stream)

  See the SSE Event Contract above for payload/EOF/heartbeat semantics. A possible sequence is `start → SDK events → psop_update → complete → EOF`; ordering and repetition depend on the workflow. Failures and cancellations use `error`/`cancelled`, not a successful `complete`. Execution records are bounded, not a full transcript.

- Error Codes

    | Status Code | Description                              |
    |-------------|------------------------------------------|
    | 422         | Invalid request body or fields           |
    | 500         | Service failure before the stream starts |
    | 503         | Concurrency limit reached, server busy   |

    > Authentication, rate limits or dependencies can fail with their HTTP status before the stream starts. Once streaming starts, no-match/execution failures use SSE `error`; HTTP 200 is not execution success. A no-match payload example is `{"type":"error","data":{"error":"PSOP_NOT_FOUND: No matching workflow found","code":"PSOP_NOT_FOUND"},"timestamp":1770000000.0}` (other event fields omitted); decide from `data.code`.

---

## 5. Execute Specific Workflow Interface

> **Workflow binding:** the center loads the requested PSOP and forwards its ID and a detached snapshot to the Host Agent without another intent search. `user_intent` supplies runtime context; it does not select a different workflow. Edits after snapshot capture apply only to subsequent executions. The Host rejects invalid or mismatched explicit metadata rather than falling back to an intent search. A missing requested PSOP returns HTTP 404 before dispatch; Host-side validation failures are reported through SSE `error` after streaming starts. The internal `/rest/v1/orchestrate/execute?psop_id=...` route follows the same binding rule. Intent-only execution remains a separate selection path.

> **AgentCard scope:** execution loads and validates only the AgentCards referenced by the selected PSOP; unrelated invalid cards in the registry do not block the workflow. A missing, invalid or duplicated Host card returns `HOST_AGENT_NOT_FOUND`, `HOST_AGENT_CARD_INVALID` or `HOST_AGENT_AMBIGUOUS`; an invalid selected instance card during role resolution returns `REGISTRY_CARD_INVALID`, a Host card-rebuild schema failure returns `REGISTRY_SCHEMA`, and an unavailable registry returns `REGISTRY_UNAVAILABLE`. These rejections happen before business dispatch.

- Typical Scenario

    The caller has found a target workflow ID via the [Search Workflow Interface](#3-search-workflow-interface), or already knows the PSOP ID from other channels, and wants to start execution directly. A typical flow is: search workflow → select target → execute specific workflow.

- Description

    Looks up the workflow by PSOP ID, starts execution via SSE stream, and pushes real-time execution progress and results.

- Interface Constraints

  - Rate limit identifier: `ext_execute_by_id`; the rate uses `flowcontrol.ratelimit.start_process_stream`.
  - The per-instance concurrency semaphore currently reuses the same `flowcontrol.ratelimit.start_process_stream` key (code default 50).
  - Response is an SSE streaming connection.

- Method

    GET

- URI

    `/api/v1/orchestrate/execute/{psop_id}`

- Request Parameters

    | Parameter    | Required | Type   | Location | Default | Description                                                       |
    |--------------|----------|--------|----------|---------|-------------------------------------------------------------------|
    | psop_id      | Yes      | string | path     | -       | PSOP workflow ID                                                  |
    | user_intent  | No       | string | query    | -       | Runtime user intent, injected as Agent context at execution time   |
    | target_agent | No       | string | query    | -       | Overrides the default Host Agent name                             |
    | lang         | No       | string | query    | -       | Response language `zh`/`en`                                       |
    | scope        | No       | string | query    | -       | Role resolution scope `tenant/site/business_object`               |
    | authorized_instances | No | string | query | - | Comma-separated authorized instance IDs; narrows the server-authorized set |
    | task_overrides | No | string | query | - | JSON object string `task_id → instance_id`                       |
    | group_overrides | No | string | query | - | JSON object string `binding_group → instance_id`                 |
    | tie_break | No | string | query | `error` | Equal-priority policy: `error` or `instance_id`               |
    | caller_id | No | string | query | - | Deprecated compatibility input; ignored. Authenticated identity is recorded |

- Request Example

    ```http
    GET /api/v1/orchestrate/execute/a1b2c3d4-e5f6-7890-abcd-ef1234567890?user_intent=Check base station energy saving rate HTTP/1.1
    Host: your-host:5001
    ```

- Response Format (SSE Event Stream)

    Same SSE event format as the [Search and Execute by Intent Interface](#4-search-and-execute-by-intent-interface).

- Error Codes

    | Status Code | Description                             |
    |-------------|-----------------------------------------|
    | 400         | Invalid `tie_break` or override parameter |
    | 404         | Specified PSOP does not exist           |
    | 503         | Concurrency limit reached, server busy   |

    In cluster mode, an initial submission also requires `Idempotency-Key` or `request_key` (otherwise 428); resume with `Last-Event-ID: job_id:seq` (invalid cursor returns 400). Disconnecting does not cancel execution; see [Storage and Multi-instance](Storage%20and%20Multi-instance.md).

---

## 6. Query Execution Record List

- Typical Scenario

   Retrieve a summary list of historical execution records for monitoring or troubleshooting past executions.

- Description

   Returns execution record summaries in reverse chronological order. Each entry includes execution ID, associated PSOP information, status, and timestamps. Does not include full events and execution_history details.

- Interface Constraints

  - Rate limit identifier: `list_executions`; the rate uses `flowcontrol.ratelimit.all_psops`.

- Method

   GET

- URI

   `/api/v1/executions`

- Request Parameters

   None.

- Request Example

   ```http
   GET /api/v1/executions
   ```

- Response Parameters (data field)

   | Parameter     | Type      | Description                                      |
   |---------------|-----------|--------------------------------------------------|
   |               | array     | List of execution record summaries               |
   | execution_id  | string    | Execution record unique identifier               |
   | psop_id       | string    | Associated PSOP ID                               |
   | psop_name     | string    | Associated PSOP name                             |
   | started_at    | string    | Start time (ISO 8601)                            |
   | completed_at  | string    | Completion time (ISO 8601)                       |
   | status        | string    | Execution status: running, success, failed, stopped       |
   | step_count    | integer   | Number of steps executed                         |
   | error         | string    | Error information (if any)                       |
   | error_code    | string    | Stable code for a known failure, e.g. `LEGACY_CREDENTIAL_REVISION_EXPIRED`; `null` otherwise |

   Records have two shapes: legacy center-streamed records contain the fields above; host-reported records (enabled by default with execution reporting) return `execution_id`, `psop_id`, `psop_revision`, `psop_name`, `started_at`, `last_received_at`, `completed_at`, `reported_outcome`, `status`, `step_count`, `event_coverage`, `declared_gaps`, `capture_status`, `projected_through`, `observed_through` and `last_cursor`, with no top-level `error` or `error_code`. Failure detail stays in `events`/the terminal event; decide from `reported_outcome`, `status` and `event_coverage`.

- Response Example

   ```json
   {
       "code": 200,
       "message": "Found 2 execution record(s)",
       "status": "success",
       "data": [
           {
               "execution_id": "7273ca6b-e75f-4a69-a645-b8bb59a3e622",
               "psop_id": "8598d5ee-56bc-4fd9-a039-865ec0137cc8",
               "psop_name": "Base Station Energy Saving Closed Loop",
               "started_at": "2026-06-02T07:01:03.994Z",
               "completed_at": "2026-06-02T07:01:25.492Z",
               "status": "success",
               "step_count": 4,
               "error": null,
               "error_code": null
           }
       ]
   }
   ```

---

## 7. Query Execution Result Details

- Typical Scenario

    After workflow execution completes (or is interrupted), the caller needs to query the full record of a specific execution, including step-level execution history, Agent interaction events, final status, etc.

- Description

    Gets the execution record details by execution ID, including execution status, step history, Agent interaction events, completion time, error information (if any), etc.

- Interface Constraints

  - Rate limit identifier: `get_execution`; the rate uses `flowcontrol.ratelimit.one_psop`.

- Method

    GET

- URI

    `/api/v1/executions/{execution_id}`

- Request Parameters

    | Parameter     | Required | Type   | Location | Default | Description          |
    |---------------|----------|--------|----------|---------|----------------------|
    | execution_id  | Yes      | string | path     | -       | Execution record ID   |

- Request Example

    ```http
    GET /api/v1/executions/exec-uuid-12345678 HTTP/1.1
    Host: your-host:5001
    ```

- Response Parameters

    | Parameter | Type    | Description                                      |
    |-----------|---------|--------------------------------------------------|
    | code      | integer | 200 indicates success                            |
    | message   | string  | Always `"success"`                               |
    | status    | string  | `"success"`                                      |
    | data      | object  | ExecutionRecord execution record object           |

    **ExecutionRecord Object Structure (data field)**: See [Appendix B: ExecutionRecord Data Structure](#appendix-b-executionrecord-data-structure).

    If the record is host-reported, `data` uses the host projection structure (see section 9 and Appendix B): `reported_outcome`, `event_coverage`, `step_history`, `execution_history`, `final_psop`, `events`, `events_truncated` and `projection_anomaly`, with no top-level `error` or `error_code`.

- Response Example

    The example uses `...` to omit nested content.

    ```text
    {
        "code": 200,
        "message": "success",
        "status": "success",
        "data": {
            "execution_id": "exec-uuid-12345678",
            "psop_id": "a1b2c3d4-...",
            "psop_name": "Energy Saving Assessment",
            "started_at": "2026-05-22T10:30:00.000000",
            "completed_at": "2026-05-22T10:31:30.000000",
            "status": "success",
            "execution_history": [ ... ],
            "final_psop": { ... },
            "events": [ ... ],
            "error": null,
            "error_code": null
        }
    }
    ```

- Error Codes

    | Status Code | Description                         |
    |-------------|-------------------------------------|
    | 404         | Specified execution record not found |

---

## 8. Sandbox Verification Interfaces

These editor-oriented endpoints are available only under `/rest/v1/orchestrate` (internal, session/bearer auth). They are intentionally not exposed by the external API.

### Start a sandbox run

- Method / URI: `POST /rest/v1/orchestrate/sandbox/{workflow_id}/run`
- Request body fields:
  - `scenario`: `success` (default), `error`, `delay`, or `negotiation`
  - `runtime_intent`: optional text, max 10,000 characters
  - `templates`: optional array of Stub overrides, max 200 entries
  - `psop`: optional current-editor PSOP snapshot; when present it is validated and takes precedence over loading `workflow_id`
  - `lang`: `zh` (default) or `en`; controls backend report text
- Optional `Idempotency-Key` request header deduplicates same-key submissions
- Response: `202` with `data.verification_id` and `data.status: queued`
- Error codes: `400` invalid snapshot/templates, `404` workflow not found, `422` role workflow (`ROLE_SANDBOX_NOT_SUPPORTED`) or invalid cards, `429` rate limited, `500` server error

### Query, inspect, and delete reports

| Method | URI | Description |
|--------|-----|-------------|
| GET    | `/rest/v1/orchestrate/sandbox/verifications` | List persisted sandbox reports |
| GET    | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` | Get report and events for a completed run |
| GET    | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}/events` | Get execution events |
| DELETE | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` | Cancel an active run or delete its persisted report |

A completed report payload contains `status`, `report`, and `events`. The `report` object includes verdict, static checks, execution path, context trace, Stub interactions, risks, suggestions, optional `error`, and `error_code` (a stable code for a known failure such as `LEGACY_CREDENTIAL_REVISION_EXPIRED`, otherwise `null`). Deletion cancels a queued/running task before removing its report and is permanent; the response returns `data.deleted = <verification_id>`.

### Stub template storage

| Method | URI | Description |
|--------|-----|-------------|
| GET | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` | List saved templates |
| PUT | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` | Replace saved templates; body is a JSON array |

Templates are limited to 200 entries. Extra fields and non-whitelisted response variables are rejected.

---

## 9. Host reporting and replay

[Endpoint inventory](ENDPOINTS.md) · [Integration, capture and replay](../design/psop-execution-reporting-en.md)

`GET /api/v1/orchestrate/psop/{psop_id}` accepts an optional `revision` query for a historical definition. A current definition with no available snapshot may return a null `revision`. Authorized account or custom identities can receive `execution_reporting_source`. The SDK uses both fields for automatic reporting. The host selects and runs a workflow. The center stores that run by `execution_id`.

| Endpoint | Use |
|---|---|
| `POST /api/v1/execution-events` | HTTPS REST ingestion with an authorized center identity or separate host token. Use `application/cloudevents+json` or `application/cloudevents-batch+json`. One source and execution per batch, up to 100 events and 1 MiB, at most 64 KiB per event. |
| `GET /api/v1/executions/{execution_id}/events` | Page through events with public API read access. |
| `GET /rest/v1/orchestrate/executions/{execution_id}/events` | Read the same pages with an internal session. |
| `GET /rest/v1/orchestrate/executions/{execution_id}/stream` | Internal read-only SSE. Resume via `after_cursor` or `Last-Event-ID`, which takes precedence. Once the acceptance window closes and the tail is reached, expect `stream_end` or HTTP 204. |

HTTP 200 returns `accepted`, `duplicates`, `contiguous_through`, `observed_through`, `missing_ranges` and `missing_ranges_truncated` directly. Preserve event IDs and content on retry. Check credentials and scope on 401/403, handle the specific conflict on 409, stop retries for the execution on 410, correct size, media or references on 413/415/422 and back off on 429/503.

Example response after accepting the first event with sequence 1.

```json
{
  "execution_id": "01b0f4d1-2323-4818-882b-39628f86a13a",
  "accepted": 1,
  "duplicates": 0,
  "contiguous_through": "1",
  "observed_through": "1",
  "missing_ranges": [],
  "missing_ranges_truncated": false
}
```

Defaults are `after_cursor=0`, `limit=100` (1–500) and `view=raw`. Set `view=timeline` for projections and `through_cursor` for an upper bound. Read top-level `events` and `next_cursor`. Advance by commit cursor, independently of host `seq`. Unknown executions return 404. `GET /api/v1/executions` and detail queries include host reports. A running record may have null `completed_at`. Check both business outcome and `event_coverage` (`collecting`, `gapped`, `complete`, `expired_incomplete`). A terminal event can arrive before earlier events.

**Replay a host timeline**

Read `last_cursor` from the execution detail and keep it as `through_cursor` for this replay. The center reads up to `limit` raw events before filtering out events without a timeline projection. **An empty page can advance the cursor.**

For example, suppose `last_cursor` is `"3"` and the first raw event is `dev.openan.workflow.execution.started.v1`. The request `GET /api/v1/executions/{execution_id}/events?view=timeline&after_cursor=0&through_cursor=3&limit=1` returns the following page.

```json
{"events": [], "next_cursor": "1"}
```

Next, request `GET /api/v1/executions/{execution_id}/events?view=timeline&after_cursor=1&through_cursor=3&limit=1`.
Use each page’s `next_cursor` as the next `after_cursor`. Compare cursors as integers and finish at the fixed upper bound. If the cursor stalls, moves backwards or exceeds the bound, stop and report a paging error.

---

## Appendices

### Appendix A: PSOP Data Structure

| Field           | Type             | Description                                                              |
|-----------------|------------------|--------------------------------------------------------------------------|
| id              | string (UUID)    | Workflow unique identifier                                                |
| name            | string           | Workflow name                                                             |
| description     | string \| null   | Brief workflow description                                                |
| created_at      | string (ISO8601) | Creation timestamp                                                        |
| steps           | array[Step]      | List of workflow steps (see Step structure below)                         |
| related_preflow | string \| null   | Associated PreFlow ID (populated when generated by SOP orchestration)      |
| user_intent     | string \| null   | Original user intent when this workflow was generated                     |
| tags            | array[string]    | Tag list for classification and retrieval                                 |
| workflow_host   | string \| null   | Declared registered host that executes this workflow; SelfLoop task names are used when absent |
| source          | string \| null   | Creation method: `graph_editor`, `ai_intent`, `solution_package` or `template` |
| creator         | string \| null   | Creator username, or `系统` for system/SPG imports                        |
| catalog_version | string \| null   | Approved role-catalog release for role workflows; required when tasks use role binding |

**Step Structure:**

| Field        | Type                         | Description                                                                                          |
|--------------|------------------------------|------------------------------------------------------------------------------------------------------|
| name         | string                       | Step identifier (e.g. `"step1"`)                                                                      |
| type         | string                       | Step success condition: `"AllSuccess"` (all subtasks must succeed), `"AnySuccess"` (any subtask succeeds) or `"SelfLoop"` (handled locally by the executing host via `onSelfTask`, with no A2A-T message to itself) |
| subtasks     | array[Task]                  | Subtask list. Subtasks have no interdependencies and can execute in parallel                          |
| next         | array[JumpCondition] \| null | Jump condition list pointing to the next step. Empty value means unconditional sequential execution  |
| layer        | integer                      | Orchestration layer: 0 = execution layer (leaf Agent), 1+ = aggregation layer (values > 1 behave like 1) |
| context_from | array[string] \| null        | Context source step list. `["*"]` means include ALL upstream ancestors (direct and indirect) in the DAG. When null and layer > 0, only direct predecessors are derived automatically |

**Task Structure:**

| Field       | Type   | Description                                                             |
|-------------|--------|-------------------------------------------------------------------------|
| task_id     | string | Unique task identifier (UUID)                                           |
| description | string | Task description                                                        |
| agent       | string | Agent name that executes this task                                       |
| skill       | string | Skill name required to execute this task                                 |
| status      | string | Task status: `"pending"` / `"running"` / `"success"` / `"failed"`       |
| binding     | string | Binding mode: `"instance"` (default) or `"role"`                        |
| role_version | string \| null | Role version; required when `binding="role"`                   |
| binding_group | string \| null | Optional binding group for role tasks; members must share role and version |

Role workflows require `catalog_version` on the PSOP, unique task IDs, and no role binding inside `SelfLoop` steps. `workflow_host` takes precedence over the host derived from unique `SelfLoop` tasks; when neither exists, the caller selects the target.

**JumpCondition Structure:**

| Field     | Type   | Description              |
|-----------|--------|--------------------------|
| step      | string | Target step name         |
| condition | string | Jump condition description |

---

### Appendix B: ExecutionRecord Data Structure

| Field             | Type             | Description                                                                                   |
|-------------------|------------------|-----------------------------------------------------------------------------------------------|
| execution_id      | string (UUID)    | Execution record unique identifier                                                            |
| psop_id           | string           | Executed PSOP workflow ID                                                                     |
| psop_name         | string           | Executed PSOP workflow name                                                                   |
| started_at        | string (ISO8601) | Execution start time                                                                          |
| completed_at      | string \| null   | Execution completion time (recorded even on failure)                                          |
| status            | string           | Execution status: `"running"` / `"success"` / `"failed"` / `"stopped"`                        |
| execution_history | array[object]    | Execution summary, not a complete replay. Legacy streamed records keep step entries with `step`, `tasks` (`task_response` records), `status` (`success` / `failed`) and optional `error`/`error_code`; host-reported records have one entry per `task_id`. See `step_history` for steps. Failed steps are retained while sibling steps complete |
| final_psop        | object \| null   | Final PSOP snapshot with task statuses at completion time                                     |
| events            | array[object]    | Execution events, including steps, `task_request` / `task_response` and optional agent interactions                   |
| error             | string \| null   | Error information when execution fails                                                        |
| error_code        | string \| null   | Stable machine-readable code for a known failure, e.g. `LEGACY_CREDENTIAL_REVISION_EXPIRED`; `null` when the failure has no code or the record predates this field. Match on this instead of the `error` text |
| catalog_version   | string \| null   | Approved role-catalog release used to resolve the role workflow                               |
| config_version    | string \| null   | Instance registry version used for role resolution                                            |
| policy_version    | string \| null   | Binding policy version applied during resolution                                              |
| execution_scope   | string \| null   | Role execution scope `tenant/site/business_object`                                            |
| bindings          | array[object] \| null | Frozen role-to-instance bindings                                                         |
| card_fingerprints | array[string] \| null | Fingerprints of the frozen AgentCard snapshots                                            |
| resolution_snapshot | object \| null | Immutable resolution envelope, independent of final task statuses and event retention     |
| template_fingerprint | string \| null | Template fingerprint                                                                      |
| snapshot_fingerprint | string \| null | Whole execution-snapshot fingerprint                                                      |
| confirm_fingerprint | string \| null | Preview confirmation digest; `null` for legacy entries without one                        |
| overrides_applied | object \| null   | Manual re-selection trace (`task_overrides`, `group_overrides`, `tie_break`)                 |

Records have two shapes: legacy center-streamed records contain the fields in the table (including `error` and `error_code`); host-reported records (enabled by default with execution reporting) return `execution_id`, `psop_id`, `psop_revision`, `psop_name`, `started_at`, `last_received_at`, `completed_at`, `reported_outcome`, `status`, `step_count`, `event_coverage`, `declared_gaps`, `capture_status`, `projected_through`, `observed_through` and `last_cursor`, with no top-level `error` or `error_code`. Failure detail stays in `events`/the terminal event; decide from `reported_outcome`, `status` and `event_coverage`.

The host detail projects `events` from only the last 1000 raw events ordered by `seq`. When `events_truncated=true`, use the paging procedure in section 9 to read earlier events.

**Host task retry example**

The outer fields of a task entry reflect the highest `attempt` number. An ongoing attempt may have no `outcome` yet. The `attempts` object contains all projected attempts keyed by their decimal string numbers. This detail excerpt shows one task that failed on its first attempt and succeeded on its second.

```json
{
  "execution_history": [
    {
      "task_id": "38735a8e-b63d-4cb2-a59a-4f7685c06ec9",
      "step_ref": "s0",
      "task_ref": "s0/t0",
      "attempt": 2,
      "outcome": "succeeded",
      "attempts": {
        "1": {"task_id": "38735a8e-b63d-4cb2-a59a-4f7685c06ec9", "step_ref": "s0", "task_ref": "s0/t0", "attempt": 1, "outcome": "failed"},
        "2": {"task_id": "38735a8e-b63d-4cb2-a59a-4f7685c06ec9", "step_ref": "s0", "task_ref": "s0/t0", "attempt": 2, "outcome": "succeeded"}
      }
    }
  ]
}
```

---

### Typical Calling Flow

```text
POST /api/v1/orchestrate/search  →  Caller reviews TopN results
                 │
         ┌───────┴──────────────────────┐
         │ Select existing workflow     │ No usable workflow
         │                              ▼
         │             POST /api/v1/orchestrate/intent
         │             Generate and save; read successful data.id
         └────────────────┬─────────────┘
                          ▼
GET /api/v1/orchestrate/execute/{psop_id}  →  SSE execution of selected workflow
                          │
                          ▼
GET /api/v1/executions  →  Obtain execution_id from the records list
                          │
                          ▼
GET /api/v1/executions/{execution_id}  →  Retrieve execution details
```

If automatic selection of an existing workflow is acceptable, call `POST /api/v1/orchestrate/execute` with only `task`. It is not a combined generation/execution endpoint; handle a no-match SSE error as described in section 4. Generation and execution have separate quotas, authentication and model requirements; successful generation does not guarantee successful execution.

## Internal frontend route inventory

These routes use `/rest/v1/orchestrate`, not `/api/v1`. Browser sessions and permitted internal identity policies apply; AgentCard writes require admin permission.

| Method | Relative path | Input/result |
| --- | --- | --- |
| GET | `/solution-packages` | List stored packages |
| GET / DELETE | `/solution-packages/{pdf_filename}` | Get/remove one stored package; missing filename returns 404 |
| POST | `/generate-psop` | Unified generation entry: PDF via multipart `source=spg_pdf`; intent/PreFlow via JSON; see sections 1 and 2 |
| PUT / DELETE | `/agent-cards/{organization}/{name}` | Admin-only registry proxy; PUT card name/organization must match URL |
| GET | `/dispatch` | Required `intent` and `agent_name`; optional `lang`; returns SSE for one registered Agent |
| POST | `/role-execution/preview` | Read-only role execution preview; request, response and error codes in the [REQ74 role execution contract](REQ74-role-execution.md) |
| POST | `/role-execution/execute` | Execute a role workflow with a confirmation digest (SSE); see the [REQ74 role execution contract](REQ74-role-execution.md) |
| GET | `/auth/plugins` | Read the current account's `disabled_plugins` and `stored` |
| PUT | `/auth/plugins` | Submit `{"disabled_plugins":["execution-center"]}`; returns the saved values and `stored: true` |
| POST | `/auth/change-password` | Change the current account password; accounts forced to change it must complete this first |
| GET / POST | `/registry/{resource}` | Allowlisted registry proxy: GET reads cards, keys, management list, review trail, operation logs and health data; POST permits semantic queries and administrator-only card registration (`agent-cards`) and review actions (`publish`, `reject`, `unpublish`, `deprecate`) |
| GET | `/role-catalog` | Optional exact `catalog_version`; approved role/skill display projection from the configured release |
| POST | `/generate-from-intent` | `user_intent`, optional `workflow_name`, `binding` (default `instance`) and role-only `catalog_version` |
| POST | `/generate-from-preflow` | `preflow`, the same generation options, and optional `agent_cards`; when omitted in instance mode, cards are read from the registry |

Encode each path component (spaces included); never concatenate untrusted names into URLs. There is no DELETE-all `/solution-packages` route. Sandbox routes are documented in section 8.

Each `disabled_plugins` item must match `^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$`; at most 256 distinct items are accepted. Preferences are stored per account; an empty list explicitly enables all plugins and affects Portal presentation only, not backend capability. `/registry/{resource}` forwards only `agent-cards`, `agent-cards/{organization}/{name}`, `keys`, `agent-cards/manage`, `agent-cards/{organization}/{name}/review-status`, `operation-logs`, `agents/health`, `agents/health/history`, `agents/health/stream`, `agent-cards/semantic-query` and `agent-cards/{organization}/{name}/{action}`; other resources return 404 and management operations require an administrator (403). POST must be same-site JSON (cross-site requests return 403, non-JSON returns 415); an unavailable registry or a non-JSON/non-stream response returns 502.
