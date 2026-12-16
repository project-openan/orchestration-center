# PSOP execution reporting

[中文](psop-execution-reporting.md) · [HTTP contract and replay](../en/Orchestration%20Center%20API%20Reference.md)

Each execution has a UUIDv4 `execution_id`. The host sends HTTPS POST requests and the center acknowledges committed data. Read status and task attempts from execution records. Reporting failures do not decide workflow success.

## Choose the identity and writer

1. **Reuse center authentication.** In `user` or `custom` mode the authenticated subject can receive `revision` and `execution_reporting_source` on `GET /api/v1/orchestrate/psop/{psop_id}`. No extra event URL or token is needed. A static read token alone does not guarantee an identity. Missing identity or revision disables automatic reporting for that workflow. Load a historical revision with `?revision=`. A temporarily unavailable snapshot can yield a null revision.
2. **Separate host token.** Configure `OPENAN_EXECUTION_HOSTS` for a dedicated `ExecutionReporter`. Inject at least 32 bytes per token via its named environment variable. Grant specific `psop_ids`. The wildcard `["*"]` grants access to all center PSOPs. The built-in Python Host uses `OPENAN_CENTER_EVENTS_URL`, `OPENAN_EXECUTION_TOKEN`, `OPENAN_EXECUTION_SOURCE` and `OPENAN_EXECUTION_SPOOL` in this mode. PSOP read credentials are separate.
3. **Center dispatch.** A center-dispatched snapshot must match host capabilities. If the built-in host also reports directly, configure the same `OPENAN_CENTER_DISPATCH_KEY` (at least 32 bytes) on both sides. The host verifies the binding and leaves the center responsible for that execution record. Do not count it twice.

```json
{
  "urn:openan:host:independent": {
    "token_env": "INDEPENDENT_HOST_TOKEN",
    "psop_ids": ["fault-diagnosis"]
  }
}
```

The existing access model shares the authenticated catalog and observation history within one domain. Verify that this scope is appropriate before enabling access. PSOP-level visibility and reporting authorization will be unified in later permission work. Account-based reporting uses that shared scope. Explicit host tokens are source-bound. `OPENAN_EXECUTION_BATCHES_PER_SECOND` defaults to 20 per host per process. When TLS terminates at a reverse proxy, configure `forwarded_allow_ips` and forward `X-Forwarded-Proto`.

The center creates immutable snapshots when a workflow is saved, published or backfilled at startup; ordinary reads remain read-only. A current definition whose snapshot is unavailable is still returned with `revision: null`, which disables reporting until a snapshot exists. Use `?revision=<revision>` to read a historical definition. Compatibility dispatch prefers the host declared by the loaded PSOP, or the unique `SelfLoop` host for legacy definitions; the caller selects a target only when neither exists, and the target must declare snapshot-dispatch capability. When the built-in Python Host enables both reporting and compatibility dispatch, set the same `OPENAN_CENTER_DISPATCH_KEY` (at least 32 bytes) in both processes; the host verifies the binding to the center execution record and the center accounts for the run.

## Delivery and replay

Use CloudEvents 1.0 at `POST /api/v1/execution-events`. Preserve `source`, execution `subject`, event `id` and decimal-string `seq` on retry. Validation, event deduplication, writes and watermark updates commit in one transaction. The single-event and batch media types, limits, response fields and cursors are in section 9 of the API reference. Keep optional traceparent and tracestate consistent with the POST headers. Event types use the prefix `dev.openan.workflow.` and suffix `.v1`.

| Event | Payload |
|---|---|
| `execution.started` | Sequence 1, psop_id and psop_revision |
| `step.started`, `step.finished` | step_ref, plus outcome at completion |
| `task.started`, `task.progressed`, `task.finished` | step_ref, task_ref, task_id and attempt. Progress uses controlled interaction labels. |
| `execution.finished` | Unique outcome of succeeded, failed or cancelled |
| `execution.gap.declared` | New event ID for a missing sequence owned by this execution. Only the run owner may declare a gap; the position still counts as a missing observation and later task states may continue |

Duplicate events are acknowledged. The terminal event may arrive first while earlier unoccupied sequences are still accepted, but a higher sequence cannot cross a known terminal. On `409 SEQUENCE_WINDOW` use contiguous_through and missing_ranges to replay persisted events. For permanently rejected ordinary events, the SDK may substitute a gap event; the center retains the missing fact. Declare only real gaps. HTTP 410 `EXECUTION_CLOSED` ends retries for that execution: Java retains the execution ID and rejection state, while Python moves the pending spool file to a rejected directory. Acknowledgements are queried by `execution_id`, so an old stream's rejection does not change a new stream's acknowledgement. Keep rejected records for diagnosis. Spools are isolated by endpoint and source; legacy spools without an address remain in the original directory. Assign concurrent instances stable `OPENAN_EXECUTION_INSTANCE` values or separate persistent directories.

Center sessions use `ContentCapture.summaries()` for readable sanitized requests, replies and local output. The default host collection does not send raw prompts, negotiation content or A2A messages. For status only pass `ContentCapture.DISABLED` in Java or `ContentCapture()` in Python. Allow structured fields explicitly. Low-level reporters can have different defaults. Configure OTLP separately.

File mode uses `data/workflow_storage/execution_observation.sqlite3` with WAL. Keep the volume and use consistent SQLite backups. SQL deployments use the configured PostgreSQL or MySQL backend. The default intake window is seven days; plan retention separately. The service keeps closure and deletion markers. Existing external execution list/detail queries and the internal `execution-records` endpoints merge observation records; task status comes from the center projection. Read execution records through REST and consume the session-protected internal stream by center commit cursor. The stream periodically rechecks the session and can remain open until the intake window closes and the tail has been read. Attachments, downloads and object retention are not part of this stage.

## Java SpringSpnDemo

Build Java source with `CenterExecutionReporting`. Engine 0.1.2 lacks that class. Provide `ORCH_URL`, `ORCH_USERNAME`, `ORCH_PASSWORD` and optionally `ORCH_CA_CERTS_PATH`. Alternatively supply `ORCH_API_TOKEN` alone for a center-issued credential. Online selection searches by intent. `Workflow.declaredHost()` checks the declaration or unique legacy SelfLoop host. Prefer `Transport Workbench Agent`, then candidates without a declared host. Skip other hosts. The bundled `psop_spn_workbench_cross_city_diagnosis` is a fixture, not a fixed selection. The demo reuses center authentication and TLS. Find the logged `execution_id` in Execution Center → Execution Records.

For the live center test, set `OPENAN_TEST_DEMO_CENTER_URL`, `OPENAN_TEST_DEMO_CENTER_SESSION` and optionally `OPENAN_TEST_DEMO_CENTER_CA`. Publish a matching SPN workflow on an isolated center. Use `Transport Workbench Agent` as host and one task per step for City1, City2 and local aggregation (`s0/t0`, `s1/t0`, `s2/t0`). The workflow ID can vary. The test compares the ID selected for this request with the ID in execution history. Run from the Java repository and check that the test ran. An unset URL skips it.

```powershell
mvn -pl samples -am '-Dtest=SpringSpnDemoE2ETest#northboundDemoIsVisibleInCenterExecutionHistory' '-Dsurefire.failIfNoSpecifiedTests=false' test
```

## Python SDK and center

Create `CenterExecutionReporting(center_url, auth)` per host identity, pass `reporting.for_psop(workflow)` as the reporter to `execute_psop`, and close on shutdown via `await asyncio.to_thread(reporting.close)`. Test with `python -m pytest tests/test_execution_observation.py -q`. The concurrency fixture explicitly executes the same definition twice. For real isolated databases supply `ORCH_POSTGRESQL_OBSERVATION_TEST_CONFIG` or `ORCH_MYSQL_OBSERVATION_TEST_CONFIG` as JSON with host, port, database, user and password.

The historical local experiment used 8 hosts, 200 executions, 1,200 events of about 1 KiB at 400 events per second via ASGI. PostgreSQL 16 reached 398 commits/s with 67 ms p95 acknowledgement latency. MySQL 8.0 reached 357/s at 427 ms using 48 connections. Neither rejected events. Repeat with your own network, PSOP sizes, pools and load duration.
