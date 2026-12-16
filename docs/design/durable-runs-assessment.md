# 持久任务接口接入评估

[English](#english) · [现网接口清单](../zh/ENDPOINTS.md) · [部署条件](../zh/存储与多实例部署.md)

**结论：暂不直接开放。** 主应用尚未注册独立任务路由。先统一任务归属、协调器生命周期和客户端重连语义，再分层接入。SDK 主动上报和执行中心回放已有独立通道，不依赖此改造。

## 已验证范围

- [启动入口](../../orchestrate/start.py)加载 [frontend_support_server.app](../../orchestrate/server/frontend_support_server.py)。主应用 OpenAPI 和路由匹配均未包含两组 `/runs` 路径。切换数据库不会自动注册路由。
- [durable_api.py](../../orchestrate/server/durable_api.py) 的 `run_router` 实现提交、列表、快照、取消和事件流。拟用前缀为 `/rest/v1/orchestrate` 和 `/api/v1`。两组共十个方法与路径组合均待接入。[测试](../../tests/test_durable_execution.py)的 `durable_api_client` 单独装载路由，只证明处理器可用。
- [旧流式入口](../../orchestrate/server/sse_executor.py)在 cluster 模式进入持久执行分支。缺幂等键时的 428 文本仍提示改用尚未开放的提交接口，随产品修复更正。不能用旧入口成功推断独立 API 可用。

## 开放前的工作与验收

| 顺序 | 风险与改造 | 通过条件 |
|---|---|---|
| 1 | 统一对象归属。外部历史列表和详情调用 history_visible，内部 execution-records 的列表、详情和删除直接经过存储处理器。对持久任务复用主体与删除检查。保留旧记录与 SDK 观察记录既有权限边界。 | 用 A、B 两个身份分别走内外路径，B 无法读取、订阅、取消或删除 A 的任务。已删除记录不得从历史别名重现。 |
| 2 | 核对身份冻结。内部使用浏览器会话，外部使用独立认证。当前 _identity_snapshot 对缺少持久身份校验契约的 custom 机器主体返回 503。不要静默改用共享身份。 | 验证未登录、过期、口令轮换、外部令牌轮换和长连接撤权。确认自定义模式拒绝策略或先补齐校验契约。 |
| 3 | 在真实 app 挂载两组路由，明确 admission 限额、语言、工作流选择和幂等键。当前独立处理器允许省略 Idempotency-Key，旧集群首次提交要求提供。工作流声明及唯一 SelfLoop 的宿主优先于回退目标。 | 用同一主体、同一入口、同一键和请求体重复提交只创建一个 job。冲突请求拒绝。明确不同入口是否共享键空间。并发执行相同 PSOP 的独立请求不得串号。 |
| 4 | 协调器按存储上下文延迟创建。应用停机目前未调用 close_durable_runs。先停止接单并等待关闭，再释放认证与数据库资源。明确无流量重启时谁触发存量任务恢复。 | 验证进程重启、租约过期、旧 worker 写回、发送后失联。状态不确定时进入 reconciliation_required，禁止盲目重新派发。 |
| 5 | 设计器接入提交、快照、续订、取消。提交成功返回 202，按 as_of_seq 续订，Last-Event-ID 采用 job_id:seq。只读观察回放使用另一套 cursor。 | 同标签刷新不重复执行。拒绝跨任务和过期游标。断开 SSE 只退订，显式取消要核对终态。HTTP 202 不代表远端任务已停止。 |

建议先交付后台权限与生命周期，再接入内部路由和设计器，最后开放外部 API。每一步同步修改双语接口清单。SQL 观察事件的写入测试不能替代双实例任务接管测试。

## English

**Recommendation: defer exposure.** The [startup module](../../orchestrate/start.py) uses [frontend_support_server.app](../../orchestrate/server/frontend_support_server.py). Its OpenAPI and route matching omit both standalone route families. Database selection cannot mount them. SDK event ingestion and replay are independent.

[run_router](../../orchestrate/server/durable_api.py) defines submission, list, snapshot, cancellation and SSE. The proposed prefixes `/rest/v1/orchestrate` and `/api/v1` would add ten method/path combinations. The [durable_api_client fixture](../../tests/test_durable_execution.py) installs the router on a separate app. [Legacy cluster streams](../../orchestrate/server/sse_executor.py) already use the durable service. Their 428 message suggests an unavailable submission route and needs correction with the product change.

| Order | Work | Acceptance |
|---|---|---|
| 1 | External history uses history_visible. Internal execution-records list, detail and deletion call storage handlers directly. Apply consistent ownership and deletion checks to durable jobs, preserving the separate legacy and SDK access rules. | A second principal cannot read, subscribe, cancel or delete another principal's run by either route family or history aliases. Deleted records stay hidden. |
| 2 | Check browser sessions, external credentials and frozen identities. _identity_snapshot returns 503 for custom machine identities lacking a durable validation contract. | Test anonymous requests, expiry, password and token rotation, and stream revocation. Keep unsupported identities closed pending a validation contract. |
| 3 | Register routers on the actual app with admission controls and explicit selection and idempotency policies. The standalone handler accepts a missing Idempotency-Key, while initial cluster submissions through the old routes require a key. Honor declared or unique SelfLoop hosts first. | Identical retries by one principal on one route create one job. Reject key conflicts. Decide cross-route key scope. Independent concurrent runs of the same PSOP must retain distinct identities. |
| 4 | Coordinators start lazily per storage context. The app does not call close_durable_runs on shutdown. Stop admissions, await coordinator closure, then release authentication and database resources. Plan recovery without incoming requests. | Test restart, lease expiry, stale workers and uncertain sends. Use reconciliation_required for ambiguous dispatch without creating a second remote task. |
| 5 | Integrate submission, snapshots, resumption and cancellation in the designer. Use as_of_seq and Last-Event-ID in job_id:seq format, separate from observation cursors. | Refresh without resubmission, reject stale or foreign cursors, distinguish disconnection from cancellation and confirm terminal state after 202. |

Stage ownership and lifecycle first, browser integration second and public exposure last. Update both inventories at each stage. SQL observation tests do not certify two-replica task recovery.
