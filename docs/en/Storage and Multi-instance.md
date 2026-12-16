# Storage and multi-instance orchestration

> 中文版本：[中文](../zh/%E5%AD%98%E5%82%A8%E4%B8%8E%E5%A4%9A%E5%AE%9E%E4%BE%8B%E9%83%A8%E7%BD%B2.md)

The selected `persistence_mode=file|postgresql|mysql` now covers PreFlows, solution-package records/links, sandbox reports/templates and durable run documents/events, in addition to PSOPs and execution history. Built-in templates remain read-only resources. Original PDFs remain temporary parsing inputs.
SQL account sessions are shared opaque tokens: only their digests persist. Password changes and account deletion fence in-flight logins and invalidate existing sessions across replicas. File-mode authentication remains single-process.

New runtime data uses `orchestration_documents` (namespace/key/revision/payload) plus explicit transaction gate tables. SQL PSOPs and execution records keep their original tables; one command commits them together over a borrowed transaction connection. Applications do not select a database vendor themselves.

## FIT login limits

The default is five logins per IP per minute. In isolated FIT environments only, set `ORCH_LOGIN_RATE_LIMIT=1000` and restart the center to override `flowcontrol.ratelimit.login`. Invalid or non-positive values fall back to five. Keep this test override out of production.

## Migration and deployment

Back up and stop file-mode writers before migration. From the repository root:

```powershell
python -m scripts.migrate_operational_storage --source-root ./data --mode mysql --dry-run
python -m scripts.migrate_operational_storage --source-root ./data --mode mysql --initialize
```

Use `postgresql` for PostgreSQL. Connection settings and secrets use existing configuration sources. Run schema initialization once, before replicas start. Migration preserves sources, checks actual target documents on every retry, rejects conflicting content and never records dry-run as completed. The script migrates PreFlows, packages and sandbox documents; it does not re-import legacy PSOP/execution/user tables. Use existing backup/import tooling for those tables. Old alternate data directories can be supplied separately after reviewing dry-run and conflicts.

```properties
persistence_mode=mysql
deployment_mode=cluster
execution_lease_seconds=30
execution_max_active=16
execution_deadline_seconds=3600
```

Aliases: `PERSISTENCE_MODE`, `ORCH_DEPLOYMENT_MODE`; `ORCH_DATA_DIR` selects the file data root. File mode permits one local writer, and `cluster` with file mode refuses to start. Cluster mode requires one shared authoritative SQL database and a pre-initialized schema. Replica startup verifies schema rather than concurrently migrating it.
All replicas need matching role/auth/model configuration. Each API replica also schedules durable execution work.

## Execution contract

The running application does not mount a standalone `/runs` router under `/api/v1` or `/rest/v1/orchestrate`. Dedicated submission, list, snapshot, subscription and cancellation routes are unavailable. Use the [mounted endpoints](ENDPOINTS.md). Independent SDK reporting and read-only replay work separately.

Single-instance execution retains its streaming lifecycle. In cluster mode an initial request reaching the durable branch of the existing execution routes requires a stable `Idempotency-Key` or non-secret `request_key`. A missing key returns 428. Resume an accepted subscription with `Last-Event-ID` in `job_id:seq` format. Disconnecting does not cancel execution. Use `error_code` for recognized failures. It may be null.

The bundled designer does not supply the key, resume after refresh or issue explicit durable cancellation. Check the chosen entry point before deployment. See the [integration assessment](../design/durable-runs-assessment.md#english) for ownership, history aliases, coordinator lifecycle and client requirements.

Submission, initial history and idempotency commit together. Terminal state, final event, result and history commit together.
`SolutionPackageManager.link_workflow` writes the package link inside one documents transaction and supports an optional `expected_revision` CAS: when supplied, it checks the source package revision and raises `StorageConflictError` if it changed. The current HTTP generation paths do not pass `expected_revision`, so reimporting the same package during generation does not return 409; PSOP save and package linking are not in one transaction either, and a link failure only logs a warning while the generation endpoint still succeeds. Callers that need strict atomicity should verify the source package revision at the business layer or orchestrate the transaction directly through the manager.

## Recovery limits

Lease fencing protects local writes; it cannot undo a network call. The actual dispatch envelope and send intent persist before Host creation. An ambiguous dispatch enters reconciliation_required and is never automatically sent again. Observed Host task/context IDs are retained. Queued sandbox inputs can be claimed by another replica under the original ID; uncertain running sandbox work is not restarted blindly.
Running sandbox cancellation or deletion leaves a tombstone so an old worker cannot publish a report later.
Host durable acceptance, idempotency, task recovery and resubscription require separate protocol/deployment verification. This implementation does not promise automatic recovery from every Host crash or exactly-once business side effects. Cancellation is a request, not proof of remote termination.
Each run kind has a shared concurrency budget and at most 128 queued jobs. Events retain the latest 2000 entries; results/history are separate. Configure global ingress rate limits in addition to per-process connection protection. Keep vector caches replica-local.
File transactions use a commit journal and a shared read/write gate; platform power-loss durability is not claimed equivalent to SQL. Do not switch back to old files after new SQL writes without exporting and reconciling those writes.

## Verification

Use `tests/test_document_storage.py`, `tests/test_shared_auth_sql.py`, `tests/test_durable_execution.py` and `tests/test_sandbox_api.py`. Existing real-vendor integration jobs include the new storage tests. Real databases are opt-in via `ORCH_MYSQL_TEST_*` / `ORCH_POSTGRESQL_TEST_*` and use disposable generated schemas. Production load-balancing, Cookie/TLS/forwarded-header policy, SSE buffering and timeouts still need deployment acceptance.

## Portal integration

- Authenticated sessions read `data.disabled_plugins` and `data.stored` with `GET /rest/v1/orchestrate/auth/plugins`. Send `{"disabled_plugins":["execution-center"]}` using `PUT` at the same path. An empty list explicitly enables all plugins. Preferences are per account and affect presentation only. Persist the data directory for file deployments.
- Upgrade the center before the Portal. Registry UI sessions use `/rest/v1/orchestrate/registry/` for allowed lookup and management operations. The center uses `AGENT_REGISTRY_URL` with its server-side `REGISTRY_ACCESS_TOKEN` or client certificate. Management, publishing, review, logs and health monitoring require administrators and cannot exceed the service account's registry grants.
- The paired 26-winter release is registry-center v1.2.0; when using another version, verify the registry routes and permissions required by the proxy first.
