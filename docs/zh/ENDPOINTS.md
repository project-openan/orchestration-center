# 编排中心接口清单

[English](../en/ENDPOINTS.md) · [请求、响应与错误](编排中心API参考.md) · [多实例边界](存储与多实例部署.md)

按实际服务的 OpenAPI 列出。公开 API 使用中心的外部认证。网页接口使用登录会话，管理操作另受角色限制。令牌签发、会话引导、探活及上报入口有各自的认证规则。旧路径仅用于兼容。

## 公开 API

| 方法 | 路径 |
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


## 内部网页接口

| 方法 | 路径 |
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


## 探活与兼容路径

| 方法 | 路径 |
|---|---|
| `GET` | `/agent-cards` |
| `GET` | `/health` |
| `GET` | `/psops` |
| `POST` | `/psops` |
| `GET` | `/psops/{workflow_id}` |
| `DELETE` | `/psops/{workflow_id}` |

`/registry/{resource}` 只转发注册中心白名单内的操作：读取 `agent-cards`、`keys` 及卡片详情；管理员可读取管理列表、审核轨迹、操作日志和健康信息，并可注册、发布、拒绝、取消发布或废弃卡片。写请求带 `Sec-Fetch-Site: cross-site` 时返回 403，内容类型不是 `application/json` 时返回 415。未列出的资源返回 404，非管理员访问管理操作返回 403。偏好接口按账号保存插件启用状态，只影响界面展示。
