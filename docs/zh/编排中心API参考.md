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

# 编排中心API参考

> English version: [English](../en/Orchestration%20Center%20API%20Reference.md)

## 使用前必读

### 简介

  编排中心是一个面向多智能体（Agent）协作的可视化编排平台，对外提供以下 RESTful API 接口，供其他系统集成调用：

  - **SOP 编排**：上传 PDF/TXT/MD 文件或提交自然语言 SOP 步骤，自动生成 PSOP 工作流。
  - **意图编排**：提交自然语言任务意图，由 LLM 自主规划生成 PSOP 工作流。
  - **检索工作流**：提交自然语言意图，匹配平台内已有工作流，返回最相关的 TopN 个工作流（含 ID、名称、描述等）。
  - **按意图检索并执行**：提交任务描述，检索已有工作流并执行，通过 SSE 推送进度与结果；无匹配时不会自动生成，中心通过 SSE `error` 报错，不向 Host 下发裸意图。
  - **执行指定工作流**：根据已知的 PSOP ID 启动执行，通过 SSE 实时推送执行进度与结果。
  - **查询执行结果**：根据执行 ID 获取工作流执行记录的详细信息。

  公开集成接口使用 **`/api/v1`**。内部浏览器/沙箱接口使用 **`/rest/v1/orchestrate`**；下文完整路径不要再拼接 `/api/v1`。随服务 OpenAPI 校验的完整方法/路径清单见[接口清单](ENDPOINTS.md)；本参考说明主要接口的契约、字段与示例。

### 响应格式

  多数业务接口（除 SSE 流式接口外）返回以下 JSON 结构。例外：`POST /api/v1/auth/token` 返回裸 `access_token` 对象，`POST /api/v1/auth/logout` 返回 `{"revoked":true}`，执行事件上报接口 `/api/v1/execution-events` 返回裸确认对象（错误为 `application/problem+json`），执行事件分页返回 `{events,next_cursor}`，`GET /health` 返回 `{"status":"ok"}`，BPMN 接口返回 `application/xml`。

  | 参数名称  | 类型     | 描述                                      |
  |-----------|----------|-------------------------------------------|
  | code      | integer  | HTTP 状态码，200 表示成功，201 表示创建成功 |
  | message   | string   | 响应消息描述                              |
  | status    | string   | 响应状态，成功为 `"success"`              |
  | data      | object   | 响应数据，具体结构参见各接口              |

  错误响应统一格式（与成功响应一致）：

  | 参数名称 | 类型    | 描述                                        |
  |----------|---------|---------------------------------------------|
  | code     | integer | HTTP 状态码（如 400、404、422、500）        |
  | message  | string 或 object | 错误描述信息；角色生成使用 `{code, message}` |
  | status   | string  | `"error"`                                    |
  | data     | object  | `null`                                       |

### 约束与限制

  - 业务接口按路由配置并发控制（Semaphore）与移动窗口限流（MovingWindowRateLimiter），详见各接口约束。
  - 限流与并发键在 `etc/conf/server.properties` 中配置：限流键为 `flowcontrol.ratelimit.<op>`，内部路由并发信号量为 `flowcontrol.parallelism.<op>`。外部 `/api/v1` 的 SOP、意图与执行接口并发信号量当前复用对应的 `flowcontrol.ratelimit.plan`、`flowcontrol.ratelimit.generate_psop`、`flowcontrol.ratelimit.start_process_stream`。默认值见该文件。
  - 受 `RateLimiter` 保护的接口超限时返回 HTTP 429；请求模型/参数校验失败返回 HTTP 422（个别接口显式使用 400，或对特定输入按接口说明返回 500）；各接口错误码表未单独列出的服务器异常返回 HTTP 500。
  - 实例模式的 SOP、意图与执行接口在注册中心没有可用 Agent 时可能返回 404，注册中心不可用时返回 503；执行接口在建立 SSE 之前也可能返回这些状态。
  - 服务端口默认为 **5001**。

---

### 认证

内部和公开 API 默认共用账号认证，提供两种账号来源：

- **数据库模式（PostgreSQL/MySQL）**：用户存储在数据库中，使用版本化密码哈希。支持用户管理；自助注册默认关闭，可通过 `auth.register.enabled=true` 显式开启。
- **文件模式**：通过 `server.conf` 的 `access_password` 配置单一密码，用户名固定为 `admin`。

HTTP 与 HTTPS 均强制认证。file 模式须配置密码哈希；SQL 空用户库首次引导须提供 `OC_ADMIN_INITIAL_PASSWORD` 或 `admin_initial_password_file`。缺配置拒绝启动，账号后端故障返回 503 而非放行匿名请求。SQL 首次引导创建的 `admin` 须先在网页完成改密并重新登录，才能获取公开 API Token；file 模式没有该强制改密步骤。

**登录：**
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<明文密码>"}'
```
密码随登录请求正文发送（生产应使用 HTTPS 保证传输机密性），由后端负责哈希。登录成功后会话令牌通过 `HttpOnly` Cookie 下发，响应体本身不含令牌。SQL 模式在存在用户表时额外返回 `must_change_password`；文件模式不返回该字段：
```json
{"code": 200, "data": {"auth_required": true, "expires_in": 43200, "username": "admin", "role": "admin", "must_change_password": false}}
```

**携带令牌的请求**（浏览器会自动携带会话 Cookie；非浏览器客户端可改用请求头）：
```bash
curl -H "Authorization: Bearer <令牌>" https://127.0.0.1:5001/rest/v1/orchestrate/workflows
```

SSE 端点（`EventSource`）使用同一会话 Cookie 认证，浏览器会自动发送；不再支持查询参数传令牌。

注册新用户（仅 PostgreSQL/MySQL 模式且已设置 `auth.register.enabled=true`）：
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username":"newuser","password":"<明文密码>"}'
```

用户管理（需管理员会话；仅 PostgreSQL/MySQL 模式）：
```bash
curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/users \
  -H "Authorization: Bearer <管理员令牌>" -H "Content-Type: application/json" \
  -d '{"username":"operator","password":"<明文密码>","role":"user","must_change_password":true}'

curl -X PUT https://127.0.0.1:5001/rest/v1/orchestrate/auth/users/operator/role \
  -H "Authorization: Bearer <管理员令牌>" -H "Content-Type: application/json" \
  -d '{"role":"admin"}'

curl -X POST https://127.0.0.1:5001/rest/v1/orchestrate/auth/users/operator/reset-password \
  -H "Authorization: Bearer <管理员令牌>" -H "Content-Type: application/json" \
  -d '{"new_password":"<新明文密码>"}'
```
`POST /auth/users` 成功返回 201，用户名重复返回 409，用户名或密码不合规返回 400。`PUT .../role` 仅接受 `user` 或 `admin`；`POST .../reset-password` 会清除待强制改密标记。两类变更都会撤销目标用户的全部会话。`admin` 账号不可删除、不可修改角色、也不可通过这些接口重置密码（403）；其自身密码请使用 `/auth/change-password`。

只读游客浏览（通过 `auth.guest.allowed=true` 显式开启）：`/auth/check` 返回 `guest_allowed: true`。未认证的 `GET`/`HEAD` 请求可以游客角色只读访问内部路径；写请求以及 `/rest/v1/orchestrate/execute`、`/dispatch` 动作仍需登录。仅管理员可用的路由会拒绝游客角色，外部 `/api/v1/*` 接口不对游客开放。

**程序登录（与网页相同账号，默认 `external.auth.mode=auto/user`）：**

```bash
curl -X POST https://127.0.0.1:5001/api/v1/auth/token \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<明文密码>"}'
```

成功响应不设置 Cookie，并带 `Cache-Control: no-store`：

```json
{"access_token":"<令牌>","token_type":"Bearer","expires_in":43200}
```

访问公开 `/api/v1/*` 时传 `Authorization: Bearer <令牌>`，Cookie 单独携带和 URL Token 均不授权。
`POST /api/v1/auth/logout` 携带该请求头撤销该 Token。改密、删除账号撤销全部会话；Token 按 TTL
过期。SQL 模式会话保存在共享数据库，重启后仍有效并可跨副本使用；文件模式重启后需重新登录。
强制初次改密的账号须先通过网页登录完成改密；两种登录共用每 IP 限流。
这是自有账号登录，不是 OAuth2 授权服务器。通过网页代理访问时路径前加 `/api/orchestrate`，保留原用户
Bearer；代理客户端证书不代表原用户。

HTTP/HTTPS 采用相同的账号认证；`verify_client=true` 额外要求 TLS 客户端证书，调用方 `verify=False`
不会关闭鉴权。显式 `bearer`/`mtls`/`custom` 旧直连接入见[传输配置](../transport-runtime.md)。

## 1. SOP 编排接口

- 典型场景

    用户持有解决方案包文档（PDF/TXT/MD 格式），或直接输入自然语言 SOP 步骤描述，需要自动生成多 Agent 协作的 PSOP 工作流。

- 功能描述

    接收 PDF/TXT/MD 文件（PDF 解析 `5. Interaction Flow`，也接受 `6. Interaction Flow` 等编号变体；保持英文主题标题，TXT/MD 直接读取全文）或 JSON 格式的 SOP 步骤文本，结合可用 Agent 列表，由 LLM 生成 PSOP 工作流并自动保存。

- 接口约束

  - 文件上传模式：仅支持 PDF、TXT、MD 格式，文件名须匹配 `^[\w\-. ]{1,128}\.(pdf|txt|md)$`。
  - 单文件不超过 100 MB。
  - PDF 文件须以 `%PDF-` 开头（magic bytes 校验）。
  - 限流标识：`sop_orchestrate`，速率由 `flowcontrol.ratelimit.plan` 决定。
  - 单实例并发信号量当前复用同一 `flowcontrol.ratelimit.plan` 键（`etc/conf/server.properties`，代码默认 10）。

- 调用方法

    POST

- URI

    `/api/v1/orchestrate/sop`

- 请求参数

    **模式 A：文件上传（multipart/form-data）**

    | 参数名称 | 是否必选 | 类型   | 值域            | 默认值 | 描述                        |
    |----------|----------|--------|-----------------|--------|-----------------------------|
    | file     | 是       | file   | PDF/TXT/MD 文件  | -      | 待解析的解决方案包文件       |
    | name     | 否       | string | -               | -      | 可选的工作流名称            |
    | binding | 否 | string | `instance` 或 `role` | `instance` | 生成模式 |
    | catalog_version | 否 | string | 精确发布版本 | - | 仅 `binding=role` 时有效 |

    **模式 B：JSON 请求体（application/json）**

    | 参数名称    | 是否必选 | 类型   | 值域 | 默认值 | 描述                      |
    |-------------|----------|--------|------|--------|---------------------------|
    | sop_content | 是       | string | -    | -      | 自然语言 SOP 步骤（Markdown） |
    | name        | 否       | string | -    | -      | 可选的工作流名称           |
    | binding | 否 | string | `instance` 或 `role` | `instance` | 生成模式 |
    | catalog_version | 否 | string | 精确发布版本 | - | 仅 `binding=role` 时有效 |

    > 按 `Content-Type` 选择一种模式。表单必须上传 `file`，不能用表单字段 `sop_content` 代替。JSON 请求必须提供 `sop_content`。

- 请求示例

    **文件上传：**

    ```http
    POST /api/v1/orchestrate/sop HTTP/1.1
    Host: your-host:5001
    Content-Type: multipart/form-data; boundary=----WebKitFormBoundary
    Authorization: Bearer <account-token>

    ------WebKitFormBoundary
    Content-Disposition: form-data; name="file"; filename="solution.pdf"
    Content-Type: application/pdf

    [PDF文件二进制数据]
    ------WebKitFormBoundary
    Content-Disposition: form-data; name="name"

    我的工作流
    ------WebKitFormBoundary--
    ```

    **JSON 请求体：**

    ```http
    POST /api/v1/orchestrate/sop HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "sop_content": "## 节能流程\n1. 收集设备状态数据\n2. 分析能耗基线\n3. 执行节能策略",
        "name": "节能评估"
    }
    ```

- 响应参数

    | 参数名称 | 类型   | 描述                           |
    |----------|--------|--------------------------------|
    | code     | integer | 201 表示创建成功               |
    | message  | string | 固定返回 `"PSOP generated and saved"` |
    | status   | string | `"success"`                    |
    | data     | object | 生成的 PSOP 工作流完整对象      |

    **PSOP 对象结构（data 字段）**: 参见 [附录 A：PSOP 数据结构](#附录-apsop-数据结构)。

- 响应示例

    以下示例用 `...` 省略嵌套内容。

    ```text
    {
        "code": 201,
        "message": "PSOP generated and saved",
        "status": "success",
        "data": {
            "id": "a1b2c3d4-...",
            "name": "节能评估",
            "description": "基于SOP生成的节能工作流",
            "created_at": "2026-05-22T10:30:00.123456",
            "steps": [ ... ],
            "related_preflow": "preflow-uuid-...",
            "user_intent": "用户原始SOP步骤文本前200字符",
            "tags": []
        }
    }
    ```

- 错误码

    | 状态码 | 说明                               |
    |--------|------------------------------------|
    | 400    | 表单缺少 `file`、文件名不合法、PDF 格式无效、SOP 内容为空、解析章节失败 |
    | 413    | 文件超过 100 MB                     |
    | 422    | 生成选项无效、`sop_content` 缺失或类型错误、字段超过长度限制 |
    | 500    | PDF 解析发生内部错误                 |
    | 503    | 并发数已满，服务器繁忙              |
JSON 请求先校验生成选项（422），再判断内容是否为空或仅含空白（400），最后校验其余 SOP 字段（422）。

---

## 2. 意图编排接口

- 典型场景

    用户仅有高层次的业务意图描述（如"帮我做一次全网节能优化"），无需提供具体步骤，由 LLM 自主规划生成工作流。

- 功能描述

    接收自然语言任务意图，结合可用 Agent 列表，由 LLM 自主规划并生成 PSOP 工作流，自动保存。

- 接口约束

  - 限流标识：`intent_orchestrate`，速率由 `flowcontrol.ratelimit.generate_psop` 决定。
  - 单实例并发信号量当前复用同一 `flowcontrol.ratelimit.generate_psop` 键（代码默认 10）。

- 调用方法

    POST

- URI

    `/api/v1/orchestrate/intent`

- 请求参数

    JSON 请求体（application/json）：

    | 参数名称 | 是否必选 | 类型   | 值域 | 默认值 | 描述                       |
    |----------|----------|--------|------|--------|----------------------------|
    | intent   | 是       | string | -    | -      | 自然语言任务意图描述        |
    | name     | 否       | string | -    | -      | 可选的工作流名称            |
    | binding | 否 | string | `instance` 或 `role` | `instance` | 生成模式 |
    | catalog_version | 否 | string | 精确发布版本 | - | 仅 `binding=role` 时有效 |

- 请求示例

    ```http
    POST /api/v1/orchestrate/intent HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "intent": "帮我做一次全网节能优化",
        "name": "全网节能优化"
    }
    ```

- 响应参数

    | 参数名称 | 类型   | 描述                           |
    |----------|--------|--------------------------------|
    | code     | integer | 201 表示创建成功               |
    | message  | string | 固定返回 `"PSOP generated and saved"` |
    | status   | string | `"success"`                    |
    | data     | object | 生成的 PSOP 工作流完整对象      |

- 响应示例

    以下示例用 `...` 省略嵌套内容。

    ```text
    {
        "code": 201,
        "message": "PSOP generated and saved",
        "status": "success",
        "data": {
            "id": "e5f6g7h8-...",
            "name": "全网节能优化",
            "description": null,
            "created_at": "2026-05-22T10:31:00.123456",
            "steps": [ ... ],
            "tags": ["节能", "全网"]
        }
    }
    ```

- 错误码

    | 状态码 | 说明                  |
    |--------|-----------------------|
    | 404    | 无可用 Agent          |
    | 422    | `intent` 字段为空或缺失（Pydantic 校验，min_length=1） |
    | 503    | 并发数已满，服务器繁忙 |

---

### 第 1、2 节共用：角色生成契约

`binding=role` 使用已批准的角色/技能定义，不需要任何已注册实例。`catalog_version` 选择精确的已配置发布版本；省略时仅对本次新请求选择当前配置的目录文件。不进行目录或实例回退。显式的模型冲突、缺失或重复动作以及任务身份变化均会导致校验失败。生成与保存校验共享固定的请求快照；保存前目录内容变化会使请求失败，而不是降级为成功。

例如，意图请求可包含：

```json
{"intent":"Analyze the service","binding":"role","catalog_version":"approved-release-v1"}
```

SOP 文件在 multipart 表单字段中携带相同选项；SOP JSON 将选项与 `sop_content` 并列提交。成功的角色 PSOP 包含 `catalog_version` 以及任务级 `binding`、`agent`（角色 ID）、`role_version`、`skill`（技能 ID）和 `task_id`。既有角色/实例混合模板仍可保存和执行，但新的角色生成只产生角色任务。

校验失败使用 HTTP 422，并在常规信封的 `message` 中返回结构化错误，例如：

```json
{"code":422,"status":"error","message":{"code":"INVALID_ROLE_SKILL","message":"Model selected an unapproved role/version/skill reference"},"data":null}
```

生成错误码为 `CATALOG_VERSION_UNAVAILABLE`、`NO_APPROVED_ROLE_SKILL`、`INVALID_ROLE_SKILL` 和 `INVALID_GENERATED_WORKFLOW`。非法的模式/版本参数组合同样返回 422。模型/服务故障仍为服务端错误（500），不记为生成内容校验失败。配置与限制见[角色绑定技术试点](角色绑定技术试点.md)。

---

## 3. 检索工作流接口

- 典型场景

    用户已知任务意图，需要先从平台中查找是否存在匹配的已有 PSOP 工作流，再决定是直接执行还是新生成一个。适用于"先查后用"的调用模式。

- 功能描述

    接收自然语言意图，通过 LLM 语义匹配平台内已保存的 PSOP 工作流，返回最相关的 TopN 个结果摘要（包含工作流 ID、名称、描述、标签等），供调用方选择或进一步操作。

- 接口约束

  - 限流标识：`retrieve_by_intent`，速率由 `flowcontrol.ratelimit.retrieve_psop` 决定。

- 调用方法

    POST

- URI

    `/api/v1/orchestrate/search`

- 请求参数

    JSON 请求体（application/json）：

    | 参数名称 | 是否必选 | 类型    | 值域        | 默认值 | 描述                                         |
    |----------|----------|---------|-------------|--------|----------------------------------------------|
    | intent   | 是       | string  | -           | -      | 自然语言意图描述，用于语义匹配已有工作流      |
    | top_n    | 否       | integer | 1 ~ 20      | 5      | 最大返回结果数，按相关度降序排列              |

- 请求示例

    ```http
    POST /api/v1/orchestrate/search HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "intent": "帮我做一次网络故障根因分析",
        "top_n": 3
    }
    ```

- 响应参数

    | 参数名称 | 类型   | 描述                                     |
    |----------|--------|------------------------------------------|
    | code     | integer | 200 表示成功                             |
    | message  | string | 如 `"Found 3 matching workflow(s)"`      |
    | status   | string | `"success"`                              |
    | data     | array  | 匹配的工作流摘要列表，按相关度降序排列     |

    **data 数组每个元素（WorkflowSearchResult）结构：**

    | 参数名称         | 类型             | 描述                                          |
    |------------------|------------------|-----------------------------------------------|
    | workflow_id      | string (UUID)    | 工作流唯一标识，可用于后续执行接口             |
    | workflow_type    | string           | 工作流类型，固定为 `"psop"`                    |
    | name             | string           | 工作流名称                                    |
    | description      | string \| null   | 工作流简要描述                                |
    | tags             | array[string]    | 标签列表                                      |
    | source           | string \| null   | 创建方式：`graph_editor`、`ai_intent`、`solution_package` 或 `template` |
    | creator          | string \| null   | 创建者用户名，或系统导入标记                  |
    | created_at       | string (ISO8601) | 创建时间戳                                    |
    | score            | float            | 相关度评分（0~1），值越大表示匹配度越高        |
    | user_intent      | string \| null   | 生成该工作流时的原始用户意图                  |
    | related_preflow  | string \| null   | 关联的 PreFlow ID                             |
    | tasks_summary    | string \| null   | 步骤/任务要点摘要                              |
    | binding          | string \| null   | 生成绑定方式：`role` 或 `instance`；旧记录可为 null |

- 响应示例

    ```json
    {
        "code": 200,
        "message": "Found 3 matching workflow(s)",
        "status": "success",
        "data": [
            {
                "workflow_id": "a1b2c3d4-...",
                "workflow_type": "psop",
                "name": "网络故障根因分析",
                "description": "自动化网络故障定位与根因分析工作流",
                "tags": ["网络", "故障", "诊断"],
                "source": "ai_intent",
                "creator": "admin",
                "created_at": "2026-05-20T09:15:00.000000",
                "score": 0.92,
                "user_intent": "帮我分析网络中断原因",
                "related_preflow": null,
                "tasks_summary": "采集告警 → 定位根因 → 输出报告",
                "binding": "instance"
            },
            {
                "workflow_id": "e5f6g7h8-...",
                "workflow_type": "psop",
                "name": "SPN故障处理",
                "description": "SPN设备故障检测与恢复流程",
                "tags": ["SPN", "故障", "恢复"],
                "source": "solution_package",
                "creator": "系统",
                "created_at": "2026-05-18T14:30:00.000000",
                "score": 0.87,
                "user_intent": "SPN故障定位和处理",
                "related_preflow": null,
                "tasks_summary": "检测 SPN 故障 → 恢复业务",
                "binding": "role"
            }
        ]
    }
    ```

- 错误码

    | 状态码 | 说明                  |
    |--------|-----------------------|
    | 500    | LLM 检索调用失败      |

---

## 3.5 获取工作流详情

- 典型场景

  通过检索接口获取工作流 ID 后，获取该工作流的完整详情。

- 功能描述

  根据 PSOP ID 获取完整工作流定义。返回所有步骤（step）、任务（subtask）、跳转条件（next condition）等细节。

- 接口约束

  - 限流标识：`get_workflow`，速率由 `flowcontrol.ratelimit.one_psop` 决定。

- 调用方法

  GET

- URI

  `/api/v1/orchestrate/psop/{psop_id}`

- 请求参数

  | 参数名  | 类型   | 必填 | 位置 | 描述                |
  |--------|--------|------|------|---------------------|
  | psop_id | string | 是   | path | PSOP 工作流唯一标识  |
  | revision | string | 否 | query | 精确快照修订（64 位十六进制）；启用执行观察时按快照读取，关闭时仍须等于当前内容修订，否则返回 404 |

- 请求示例

  ```http
  GET /api/v1/orchestrate/psop/06cb53d9-de27-4adf-9898-2eae5afcf888
  ```

- 返回参数（data 字段）

  详见 [PSOP 数据结构](#附录-apsop-数据结构)。

  传入 `revision` 且启用执行观察时，返回该修订的定义与元数据（含 `revision`，授权身份还可能收到 `execution_reporting_source`），找不到返回 404；未启用执行观察时，`revision` 必须等于当前 PSOP 的内容修订（`psop_revision`），否则返回 404，匹配时返回当前定义并附带 `revision`。详见第 9 节。

- 错误码

  | 状态码 | 说明                  |
  |--------|-----------------------|
  | 404    | 指定 ID（或指定 revision）的工作流不存在 |
  | 422    | `revision` 不是 64 位十六进制字符串 |
  | 500    | 服务器内部错误         |

---

## 3.6 获取工作流 BPMN 格式

- 典型场景

  需要将编排中心的已有工作流导入标准 BPMN 工具（Camunda Modeler、bpmn.io 等）进行查看或二次建模时，按 ID 获取该工作流的 BPMN 2.0 表示。

- 功能描述

  按 PSOP ID 查询工作流。实现上先通过与 3.5 相同的查询路径取出 PSOP，再在服务端将 PSOP 转换为 BPMN 2.0 XML（`orchestrate.core.bpmn_converter`），BPMN 不单独存储。转换规则：每个 PSOP step 映射为一个 `bpmn:task`（子任务的 Agent/技能写入 `documentation`），`next` 跳转映射为 `sequenceFlow`，多分支跳转生成排他网关，跳转条件生成 `conditionExpression`；文档附带 `BPMNDiagram` 图形信息，可直接渲染。

- 接口约束

  - 限流标识：`get_workflow`，速率由 `flowcontrol.ratelimit.one_psop` 决定。
  - 响应为 `application/xml`（BPMN 2.0 文档），不是第 1.3 节的 JSON 信封。

- 调用方法

  GET

- URI

  `/api/v1/orchestrate/psop/{psop_id}/bpmn`

- 请求参数

  | 参数名  | 类型   | 必填 | 位置 | 描述                |
  |--------|--------|------|------|---------------------|
  | psop_id | string | 是   | path | PSOP 工作流唯一标识  |

- 请求示例

  ```http
  GET /api/v1/orchestrate/psop/06cb53d9-de27-4adf-9898-2eae5afcf888/bpmn
  ```

- 返回参数

  响应体即 BPMN 2.0 XML 文档（`bpmn:definitions` 根元素，含 `bpmn:process` 与 `bpmndi:BPMNDiagram`）；`Content-Disposition` 携带建议文件名（ASCII 回退 + RFC 5987 `filename*=UTF-8''`，支持中文工作流名）。

- 错误码

  | 状态码 | 说明                        |
  |--------|-----------------------------|
  | 404    | 指定 ID 的工作流不存在       |
  | 500    | 转换或服务器内部错误         |

---

### SSE 事件契约

执行接口返回 `text/event-stream`。从 `data:` 帧解析 JSON，忽略空行和 `: heartbeat` 等心跳注释。转发层保留 SDK 原始载荷，不把所有帧统一成固定字段结构。多数事件使用 `type`/`data`/`timestamp`，早期错误也可能仅带顶层 `message`；字段取决于事件生产方，不能假定总有 agent、request 或 execution_history。

| 事件族 | 含义与消费方式 |
| --- | --- |
| `start` | 搜索、加载或下发阶段，可能多次出现；存在时读取 `data.phase`。 |
| `psop_update` | `data.psop` 中的工作流快照，兼容对象或序列化 JSON。 任务按步骤名和子任务下标定位。中心在转发 `task_request` 前将任务标记为 `running`，再根据 `task_status_changed` 更新状态。工作流取消时，仅将运行中的任务标记为 `cancelled`。 |
| SDK 事件 | 原样转发任务、步骤、Agent、路由、协商、通知和授权等事件，不是固定十一种；未知类型应安全忽略或记录类型。 |
| `step_failed` | 命名步骤失败。只结束 `data.step` 对应的步骤，其他并行步骤仍可返回结果。等待工作流终态后再结束订阅。 |
| `complete`、`error`、`cancelled` | 执行终态，取消不代表成功；错误说明可能在 data 或顶层 message。 |

编排中心不生成 `init`，也不保证发送命名 `event: close` 或 JSON `close` 帧。通过传输 EOF 判断连接结束；没有执行终态的 EOF 不能视为成功。心跳只表示连接活跃。这里是单任务执行流，不是与任务状态无关的独立 Notification-T 订阅。

`step_failed` 不是执行终态：该步骤在 `execution_history` 中标记为 `failed`（如有则附带 `error`/`error_code`），同批并行兄弟步骤仍会完成并保留结果，整体结果以最终终态事件为准。

执行记录只保存有界事件尾部（当前上限 1000），丢弃早期事件时在 events 数组头部增加 type=events_truncated、data.dropped 标记事件（最多 1000 条保留事件加该标记）。转发层按步骤汇总 `execution_history`（`step`、`tasks`、`status`，失败步骤含 `error`/`error_code`），但这不是完整回放，事件队列溢出或截断时历史可能不完整。

### 解析示例（Python）

先通过账号登录取得 `OC_TOKEN`，将 `PSOP_ID` 设置为已保存工作流 ID。下面使用本机 HTTP；HTTPS 设置 `OC_BASE_URL`，通过 `REQUESTS_CA_BUNDLE` 信任部署 CA。监听器开启 mTLS 时还需提供客户端证书/私钥。生产不要关闭服务端证书校验。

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
    timeout=(10, 60),  # 读取空闲超时；编排中心通常每 15 秒发送心跳
) as response:
    response.raise_for_status()
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        event = json.loads(line[5:].strip())
        kind = event.get("type")
        print(kind)  # 共享日志中不输出可能敏感的事件载荷。
        if kind in {"complete", "error", "cancelled"}:
            terminal = True
            break
if not terminal:
    raise RuntimeError("执行流结束，但未收到执行终态")
```

## 4. 按意图检索并执行接口

- 典型场景

    流程库中已有可用工作流，调用方只提供任务描述，由系统检索并选择流程执行。如果需要审核选择结果，请先检索再按 ID 执行。

- 功能描述

    接收任务描述，检索已有 PSOP，并把选中的 ID 与快照下发给 Host Agent 执行。此接口不会自动生成或保存新工作流。中心检索不到可用 PSOP 时，既不生成新流程，也不向 Host 下发裸意图；中心通过 SSE `error` 返回 `No matching workflow found` 并记录失败，而不是成功 `complete`。只有内部 `/dispatch` 兼容入口会把原始意图直接透传给 Host。需要新流程时，先调用 `POST /api/v1/orchestrate/intent`，该接口生成并保存 PSOP；成功后读取响应 `data.id`，再调用 `GET /api/v1/orchestrate/execute/{psop_id}`。不要在收到无匹配错误后无条件重试执行接口。

- 接口约束

  - 限流标识：`ext_execute_auto`，速率由 `flowcontrol.ratelimit.start_process_stream` 决定。
  - 单实例并发信号量当前复用同一 `flowcontrol.ratelimit.start_process_stream` 键（代码默认 50）。
  - 响应为 SSE 流式连接，请确保客户端支持 `text/event-stream` 类型的长连接。

- 调用方法

    POST

- URI

    `/api/v1/orchestrate/execute`

- 请求参数

    JSON 请求体（application/json）：

    | 参数名称 | 是否必选 | 类型   | 值域 | 默认值 | 描述                                   |
    |----------|----------|--------|------|--------|----------------------------------------|
    | task     | 是       | string | 1–10000 字符 | - | 用于检索已有工作流的任务描述，不触发生成 |
    | name     | 否       | string | 最多 256 字符 | - | 已弃用，仅兼容接收，忽略且无效果；新流程名称在意图编排接口设置 |
    | scope | 否 | string | 最多 512 字符 | - | 角色解析范围 `tenant/site/business_object` |
    | authorized_instances | 否 | array[string] | 服务端授权实例子集 | - | 只能收窄服务端授权集；空数组表示无授权 |
    | task_overrides | 否 | object | `task_id → instance_id` | - | 角色任务手动改选 |
    | group_overrides | 否 | object | `binding_group → instance_id` | - | 绑定组手动改选 |
    | tie_break | 否 | string | `error` 或 `instance_id` | `error` | 同优先级候选并列时的策略 |
    | caller_id | 否 | string | 最多 256 字符 | - | 已弃用，仅兼容接收；记录认证身份 |

    查询参数（可选）：`target_agent` 覆盖默认 Host Agent 名称；`lang` 指定响应语言 `zh`/`en`。

    > 集群模式（`deployment_mode=cluster`）下，首次提交还须提供 `Idempotency-Key` 请求头或非敏感 `request_key` 查询参数，否则返回 HTTP 428；已接受的订阅用 `Last-Event-ID: job_id:seq` 续订，非法游标返回 400。断开订阅不等于取消执行。见[存储与多实例部署](存储与多实例部署.md)。

    > 当前实现中 `tie_break` 按字符串接收，仅 `error` 或 `instance_id` 有效；传入其他值会在解析阶段失败为 HTTP 500，而不是请求模型校验的 422。调用方须只传这两个值。

- 请求示例

    ```http
    POST /api/v1/orchestrate/execute HTTP/1.1
    Host: your-host:5001
    Content-Type: application/json
    Authorization: Bearer <account-token>

    {
        "task": "帮我做一次网络故障根因分析"
    }
    ```

- 响应格式（SSE 事件流）

  载荷、EOF 与心跳语义见上方 SSE 事件契约。一种可能序列是 `start → SDK 事件 → psop_update → complete → EOF`，具体顺序与次数取决于工作流。失败和取消使用 `error`/`cancelled`，不是成功 `complete`。执行记录有大小边界，不是完整会话记录。

- 错误码

    | 状态码 | 说明                              |
    |--------|-----------------------------------|
    | 422    | 请求体或字段校验失败               |
    | 500    | 流建立前发生服务错误               |
    | 503    | 并发数已满，服务器繁忙             |

    > 流建立前仍可能因认证、限流或依赖故障返回对应的 HTTP 错误；流已建立后的无匹配或执行错误通过 SSE `error` 推送，HTTP 200 不能视为执行成功。无匹配错误载荷示例为 `{"type":"error","data":{"error":"PSOP_NOT_FOUND: No matching workflow found","code":"PSOP_NOT_FOUND"},"timestamp":1770000000.0}`（其他事件字段省略）；请以 `data.code` 判断。

---

## 5. 执行指定工作流接口

> **工作流绑定**：中心加载请求指定的 PSOP，将其 ID 与独立快照下发给 Host Agent，不再按意图重新检索。`user_intent` 只提供运行上下文，不会重新选择工作流；快照捕获后的编辑只影响后续执行。Host 对无效或不一致的显式元数据报错，不降级为意图检索。指定 PSOP 不存在时，在下发前返回 HTTP 404；流已建立后的 Host 校验失败通过 SSE `error` 表达。内部 `/rest/v1/orchestrate/execute?psop_id=...` 同样遵循此规则。仅按意图执行仍是独立的选择路径。

> **AgentCard 作用域**：执行只加载并校验所选 PSOP 引用的 AgentCard；注册中心中未被引用的无效卡片不会阻断该工作流。宿主卡缺失、无效或同名多卡分别返回 `HOST_AGENT_NOT_FOUND`、`HOST_AGENT_CARD_INVALID`、`HOST_AGENT_AMBIGUOUS`；角色解析中选定实例卡无效返回 `REGISTRY_CARD_INVALID`，Host 重建卡片校验失败返回 `REGISTRY_SCHEMA`，无法加载注册表返回 `REGISTRY_UNAVAILABLE`。这些拒绝发生在业务派发之前。

- 典型场景

    调用方先通过 [检索工作流接口](#3-检索工作流接口) 查到了目标工作流 ID，或从其他渠道已知 PSOP ID，希望直接启动执行。典型流程为：检索工作流 → 选择目标 → 执行指定工作流。

- 功能描述

    根据 PSOP ID 查找工作流，以 SSE 流方式启动执行，实时推送执行进度与结果。

- 接口约束

  - 限流标识：`ext_execute_by_id`，速率由 `flowcontrol.ratelimit.start_process_stream` 决定。
  - 单实例并发信号量当前复用同一 `flowcontrol.ratelimit.start_process_stream` 键（代码默认 50）。
  - 响应为 SSE 流式连接。

- 调用方法

    GET

- URI

    `/api/v1/orchestrate/execute/{psop_id}`

- 请求参数

    | 参数名称     | 是否必选 | 类型   | 位置   | 默认值 | 描述                                           |
    |--------------|----------|--------|--------|--------|------------------------------------------------|
    | psop_id      | 是       | string | path   | -      | PSOP 工作流 ID                                  |
    | user_intent  | 否       | string | query  | -      | 运行时用户意图，用于 Agent 上下文注入，执行时传入 |
    | target_agent | 否       | string | query  | -      | 覆盖默认 Host Agent 名称                         |
    | lang         | 否       | string | query  | -      | 响应语言 `zh`/`en`                               |
    | scope        | 否       | string | query  | -      | 角色解析范围 `tenant/site/business_object`       |
    | authorized_instances | 否 | string | query | - | 逗号分隔的授权实例 ID，只能收窄服务端授权集 |
    | task_overrides | 否 | string | query | - | JSON 对象字符串 `task_id → instance_id` |
    | group_overrides | 否 | string | query | - | JSON 对象字符串 `binding_group → instance_id` |
    | tie_break | 否 | string | query | `error` | 同优先级策略：`error` 或 `instance_id` |
    | caller_id | 否 | string | query | - | 已弃用，仅兼容接收；记录认证身份 |

- 请求示例

    ```http
    GET /api/v1/orchestrate/execute/a1b2c3d4-e5f6-7890-abcd-ef1234567890?user_intent=帮我查基站节能率 HTTP/1.1
    Host: your-host:5001
    ```

- 响应格式（SSE 事件流）

    与 [按意图检索并执行接口](#4-按意图检索并执行接口) 相同的 SSE 事件格式。

- 错误码

    | 状态码 | 说明                  |
    |--------|-----------------------|
    | 400    | `tie_break` 或改选参数非法 |
    | 404    | 指定 PSOP 不存在      |
    | 503    | 并发数已满，服务器繁忙 |

    集群模式下，首次提交还须提供 `Idempotency-Key` 或 `request_key`（否则 428）；续订使用 `Last-Event-ID: job_id:seq`（非法游标 400）。断开订阅不等于取消执行；详见[存储与多实例部署](存储与多实例部署.md)。

---

## 6. 查询执行记录列表

- 典型场景

  获取历史执行记录的摘要列表，用于监控或排查历史执行情况。

- 功能描述

  返回按时间倒序排列的执行记录摘要，每条包含执行 ID、关联的 PSOP 信息、状态和时间戳。不包含完整的 events 和 execution_history 细节。

- 接口约束

  - 限流标识：`list_executions`，速率由 `flowcontrol.ratelimit.all_psops` 决定。

- 调用方法

  GET

- URI

  `/api/v1/executions`

- 请求参数

  无。

- 请求示例

  ```http
  GET /api/v1/executions
  ```

- 返回参数（data 字段）

  | 参数名        | 类型      | 描述                           |
  |--------------|-----------|--------------------------------|
  |              | array     | 执行记录摘要列表               |
  | execution_id | string    | 执行记录唯一标识               |
  | psop_id      | string    | 关联的 PSOP ID                 |
  | psop_name    | string    | 关联的 PSOP 名称               |
  | started_at   | string    | 开始时间（ISO 8601）           |
  | completed_at | string    | 完成时间（ISO 8601）           |
  | status       | string    | 执行状态：running、success、failed、stopped |
  | step_count   | integer   | 执行的步骤数                   |
  | error        | string    | 错误信息（如有）               |
  | error_code   | string    | 已知失败的稳定错误码，例如 `LEGACY_CREDENTIAL_REVISION_EXPIRED`；否则为 `null` |

  记录分两类：中心旧流式记录包含上表字段；宿主上报记录（默认随执行上报启用）返回 `execution_id`、`psop_id`、`psop_revision`、`psop_name`、`started_at`、`last_received_at`、`completed_at`、`reported_outcome`、`status`、`step_count`、`event_coverage`、`declared_gaps`、`capture_status`、`projected_through`、`observed_through`、`last_cursor`，不含顶层 `error`/`error_code`。失败详情在 `events`/终态事件中；程序判断请读 `reported_outcome`、`status` 与 `event_coverage`。

- 返回示例

  ```json
  {
      "code": 200,
      "message": "Found 2 execution record(s)",
      "status": "success",
      "data": [
          {
              "execution_id": "7273ca6b-e75f-4a69-a645-b8bb59a3e622",
              "psop_id": "8598d5ee-56bc-4fd9-a039-865ec0137cc8",
              "psop_name": "基站节能闭环",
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

## 7. 查询执行结果详情

- 典型场景

    工作流执行完成后（或执行中断后），调用方需要查询某次执行的完整记录，包括步骤级执行历史、Agent 交互事件、最终状态等。

- 功能描述

    根据执行 ID 获取执行记录详情，包含执行状态、步骤历史、Agent 交互事件、完成时间、错误信息（如有）等。

- 接口约束

  - 限流标识：`get_execution`，速率由 `flowcontrol.ratelimit.one_psop` 决定。

- 调用方法

    GET

- URI

    `/api/v1/executions/{execution_id}`

- 请求参数

    | 参数名称      | 是否必选 | 类型   | 位置 | 默认值 | 描述           |
    |---------------|----------|--------|------|--------|----------------|
    | execution_id  | 是       | string | path | -      | 执行记录 ID     |

- 请求示例

    ```http
    GET /api/v1/executions/exec-uuid-12345678 HTTP/1.1
    Host: your-host:5001
    ```

- 响应参数

    | 参数名称 | 类型   | 描述                                          |
    |----------|--------|-----------------------------------------------|
    | code     | integer | 200 表示成功                                  |
    | message  | string | 固定返回 `"success"`                          |
    | status   | string | `"success"`                                   |
    | data     | object | ExecutionRecord 执行记录对象                   |

    **ExecutionRecord 对象结构（data 字段）**：参见 [附录 B：ExecutionRecord 数据结构](#附录-bexecutionrecord-数据结构)。

    若记录来自宿主上报，`data` 使用宿主投影结构（见第 9 节与附录 B）：包含 `reported_outcome`、`event_coverage`、`step_history`、`execution_history`、`final_psop`、`events`、`events_truncated`、`projection_anomaly` 等，不含顶层 `error`/`error_code`。

- 响应示例

    以下示例用 `...` 省略嵌套内容。

    ```text
    {
        "code": 200,
        "message": "success",
        "status": "success",
        "data": {
            "execution_id": "exec-uuid-12345678",
            "psop_id": "a1b2c3d4-...",
            "psop_name": "节能评估",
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

- 错误码

    | 状态码 | 说明                      |
    |--------|---------------------------|
    | 404    | 指定执行记录不存在         |

---

## 8. 沙箱验证接口

以下面向编辑器的接口只挂载在 `/rest/v1/orchestrate`（内部 API，会话/Bearer 认证）下，不对外部 API 暴露。

### 启动沙箱

- 方法 / URI：`POST /rest/v1/orchestrate/sandbox/{workflow_id}/run`
- 请求体字段：
  - `scenario`：`success`（默认）、`error`、`delay` 或 `negotiation`
  - `runtime_intent`：可选文本，最大 10,000 字符
  - `templates`：可选 Stub 模板数组，最多 200 条
  - `psop`：可选当前编辑器 PSOP 快照；存在时先校验并优先于按 `workflow_id` 加载
  - `lang`：`zh`（默认）或 `en`，控制后端报告文案
- 可选请求头 `Idempotency-Key` 用于同键提交的去重
- 响应：`202`，返回 `data.verification_id` 和 `data.status: queued`
- 错误码：`400` 快照或模板非法，`404` 工作流不存在，`422` 角色工作流（`ROLE_SANDBOX_NOT_SUPPORTED`）或卡片非法，`429` 限流，`500` 服务错误

### 查询、详情与删除

| 方法 | URI | 描述 |
|------|-----|------|
| GET    | `/rest/v1/orchestrate/sandbox/verifications` | 查询持久化沙箱报告列表 |
| GET    | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` | 获取已完成报告和事件 |
| GET    | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}/events` | 获取执行事件 |
| DELETE | `/rest/v1/orchestrate/sandbox/verifications/{verification_id}` | 取消运行中的验证或删除持久化报告 |

已完成报告负载包含 `status`、`report` 和 `events`。`report` 包含结论、静态检查、执行路径、上下文链路、Stub 交互、风险、建议、可选错误信息 `error`，以及 `error_code`（已知失败的稳定错误码，例如 `LEGACY_CREDENTIAL_REVISION_EXPIRED`，否则为 `null`）。删除运行中验证时会先取消后台任务，再移除报告；删除操作不可恢复，响应返回 `data.deleted = <verification_id>`。

### Stub 模板存储

| 方法 | URI | 描述 |
|------|-----|------|
| GET | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` | 查询已保存模板 |
| PUT | `/rest/v1/orchestrate/sandbox/templates/{workflow_id}` | 替换已保存模板；请求体是 JSON 数组 |

模板最多 200 条；额外字段和非白名单响应变量会被拒绝。

---

## 9. 宿主独立上报与回放

[接口清单](ENDPOINTS.md) · [接入、采集与重放策略](../design/psop-execution-reporting.md)

`GET /api/v1/orchestrate/psop/{psop_id}` 可传查询参数 `revision` 获取历史定义。当前定义可用但快照尚不可用时，`revision` 可为 null。支持上报的账号或自定义身份可收到 `execution_reporting_source`。SDK 依据两项决定能否自动上报。宿主选择并执行工作流，中心按 `execution_id` 持久化本次运行。

| 接口 | 使用方式 |
|---|---|
| `POST /api/v1/execution-events` | HTTPS REST 上报。使用现有获授权身份或独立宿主令牌。媒体类型为 `application/cloudevents+json` 或 `application/cloudevents-batch+json`，每批同一来源及执行，最多 100 条和 1 MiB，单条最多 64 KiB。 |
| `GET /api/v1/executions/{execution_id}/events` | 外部事件分页。使用公开 API 读取权限。 |
| `GET /rest/v1/orchestrate/executions/{execution_id}/events` | 内部会话读取相同分页数据。 |
| `GET /rest/v1/orchestrate/executions/{execution_id}/stream` | 内部只读 SSE。用 `after_cursor` 或 `Last-Event-ID` 续订，后者优先。接收窗口关闭且读到尾部后可收到 `stream_end` 或 HTTP 204。 |

成功写入返回 HTTP 200，直接读取 `accepted`、`duplicates`、`contiguous_through`、`observed_through`、`missing_ranges`、`missing_ranges_truncated`。重复发送保留相同事件 ID 和内容。401/403 需核对身份和授权，409 需按冲突类型处理，410 结束该执行的重试，413/415/422 检查大小、格式和引用，429/503 退避后重试。

首次写入序号 1 的事件后，响应体示例如下。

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

分页默认 `after_cursor=0`、`limit=100`（1–500）、`view=raw`。`view=timeline` 返回投影，`through_cursor` 可限制上界。读取顶层 `events` 和 `next_cursor`。按提交游标推进，不能把宿主 `seq` 当作中心游标。找不到执行时返回 404。`GET /api/v1/executions` 和详情合并宿主记录，运行中 `completed_at` 可为 null。请同时检查业务结果和 `event_coverage`（`collecting`、`gapped`、`complete`、`expired_incomplete`），终态先到时可能还有缺口。

**分页回放宿主时间线**

从执行详情读取 `last_cursor`，本轮固定用它作为 `through_cursor`。中心先按 `limit` 读取原始事件，再过滤没有时间线投影的事件。因此，**空页也可能推进游标**。

例如，`last_cursor` 为 `"3"`，第一条原始事件是 `dev.openan.workflow.execution.started.v1`。请求 `GET /api/v1/executions/{execution_id}/events?view=timeline&after_cursor=0&through_cursor=3&limit=1` 得到以下响应。

```json
{"events": [], "next_cursor": "1"}
```

下一页请求 `GET /api/v1/executions/{execution_id}/events?view=timeline&after_cursor=1&through_cursor=3&limit=1`。
每页用 `next_cursor` 更新 `after_cursor`。按整数比较游标，到达固定上界即结束。若到达上界前游标未前进或超过上界，停止并报告分页异常，避免循环。

---

## 附录

### 附录 A：PSOP 数据结构

| 字段名          | 类型             | 描述                                                        |
|-----------------|------------------|-------------------------------------------------------------|
| id              | string (UUID)    | 工作流唯一标识                                                |
| name            | string           | 工作流名称                                                    |
| description     | string \| null   | 工作流简要描述                                                |
| created_at      | string (ISO8601) | 创建时间戳                                                    |
| steps           | array[Step]      | 工作流步骤列表（见下方 Step 结构）                             |
| related_preflow | string \| null   | 关联的 PreFlow ID（由 SOP 编排生成时填充）                     |
| user_intent     | string \| null   | 生成该工作流的原始用户意图                                    |
| tags            | array[string]    | 标签列表，用于分类和检索                                      |
| workflow_host   | string \| null   | 声明执行该工作流的已注册 Host 名称；缺少时由 SelfLoop 任务名推导 |
| source          | string \| null   | 创建方式：`graph_editor`、`ai_intent`、`solution_package` 或 `template` |
| creator         | string \| null   | 创建者用户名，或系统/SPG 导入的 `系统`                          |
| catalog_version | string \| null   | 角色工作流所属的已批准角色目录发布版本；含角色任务时必填          |

**Step 结构：**

| 字段名      | 类型                   | 描述                                                              |
|-------------|------------------------|-------------------------------------------------------------------|
| name        | string                 | 步骤标识（如 `"step1"`）                                          |
| type        | string                 | 步骤成功条件：`"AllSuccess"`（全部子任务成功）、`"AnySuccess"`（任一子任务成功）或 `"SelfLoop"`（由执行宿主本地 `onSelfTask` 处理，不向自身发送 A2A-T 消息） |
| subtasks    | array[Task]            | 子任务列表，子任务间无依赖，可并行执行                            |
| next        | array[JumpCondition] \| null | 跳转条件列表，指向下一步骤；空值表示无条件顺序执行              |
| layer       | integer                | 编排层级：0 = 执行层（叶子 Agent），1+ = 聚合层（>1 按 1 处理）  |
| context_from | array[string] \| null  | 上下文来源步骤列表。`["*"]` 表示包含 DAG 中全部上游祖先（直接与间接）的输出；为 null 且 layer > 0 时只自动取直接前驱 |

**Task 结构：**

| 字段名      | 类型   | 描述                               |
|-------------|--------|------------------------------------|
| task_id     | string | 唯一任务标识 (UUID)                |
| description | string | 任务描述                           |
| agent       | string | 执行该任务的 Agent 名称            |
| skill       | string | 执行该任务所需的技能名称           |
| status      | string | 任务状态：`"pending"` / `"running"` / `"success"` / `"failed"` |
| binding     | string | 绑定方式：`"instance"`（默认）或 `"role"`                     |
| role_version | string \| null | 角色版本；`binding="role"` 时必填                         |
| binding_group | string \| null | 角色任务可选绑定组；同组任务必须使用相同角色与版本        |

角色工作流要求 PSOP 提供 `catalog_version`，任务 ID 唯一，且 `SelfLoop` 步骤不支持角色绑定。`workflow_host` 优先于唯一 `SelfLoop` 任务声明的宿主；两者都未提供时由调用方指定目标。

**JumpCondition 结构：**

| 字段名    | 类型   | 描述                 |
|-----------|--------|----------------------|
| step      | string | 目标步骤名称         |
| condition | string | 跳转条件描述         |

---

### 附录 B：ExecutionRecord 数据结构

| 字段名            | 类型             | 描述                                                    |
|-------------------|------------------|---------------------------------------------------------|
| execution_id      | string (UUID)    | 执行记录唯一标识                                          |
| psop_id           | string           | 执行的 PSOP 工作流 ID                                    |
| psop_name         | string           | 执行的 PSOP 工作流名称                                    |
| started_at        | string (ISO8601) | 执行开始时间                                              |
| completed_at      | string \| null   | 执行完成时间（失败时仍会记录）                            |
| status            | string           | 执行状态：`"running"` / `"success"` / `"failed"` / `"stopped"` |
| execution_history | array[object]    | 执行摘要，不是完整回放。旧流式记录按步骤给出 `step`、`tasks`（`task_response` 记录）、`status`（`success` / `failed`）及可选 `error`/`error_code`；宿主上报记录按 `task_id` 聚合，每个任务一项，步骤另见 `step_history`。失败步骤在并行兄弟完成期间保留 |
| final_psop        | object \| null   | 执行完成时带任务状态的最终 PSOP 快照                       |
| events            | array[object]    | 执行事件，含步骤、`task_request` / `task_response` 和可选的 Agent 交互 |
| error             | string \| null   | 执行失败时的错误信息                                      |
| error_code        | string \| null   | 已知失败的稳定、可供程序判断的错误码，例如 `LEGACY_CREDENTIAL_REVISION_EXPIRED`；失败无错误码或记录早于该字段时为 `null`。请依据此字段而非 `error` 文本判断 |
| catalog_version   | string \| null   | 角色工作流解析使用的已批准角色目录发布版本                    |
| config_version    | string \| null   | 角色解析使用的实例注册表版本                                |
| policy_version    | string \| null   | 角色解析应用的绑定策略版本                                  |
| execution_scope   | string \| null   | 角色执行范围 `tenant/site/business_object`                  |
| bindings          | array[object] \| null | 冻结的角色到实例绑定                                   |
| card_fingerprints | array[string] \| null | 冻结的 AgentCard 快照指纹                              |
| resolution_snapshot | object \| null | 不可变解析信封，独立于最终任务状态与事件保留               |
| template_fingerprint | string \| null | 模板指纹                                                |
| snapshot_fingerprint | string \| null | 执行快照整体指纹                                        |
| confirm_fingerprint | string \| null | 预览确认摘要；无确认摘要的旧条目为 `null`                 |
| overrides_applied | object \| null   | 手动改选追踪（`task_overrides`、`group_overrides`、`tie_break`） |

中心旧流式记录使用上表字段。宿主上报记录使用另一组字段：`reported_outcome`、`event_coverage`（`collecting`/`gapped`/`complete`/`expired_incomplete`）、`declared_gaps`、`capture_status`、`psop_revision`、`projected_through`、`observed_through`、`last_cursor`、`last_received_at`、`step_history`、`projection_anomaly` 等，**不含顶层 `error`/`error_code`**；失败详情保存在终态事件与 `events` 中。

宿主详情的 `events` 只投影按 `seq` 排序后最后 1000 条原始事件。若 `events_truncated=true`，按第 9 节分页读取更早的事件。

**宿主任务重试示例**

任务项的外层字段来自 `attempt` 最大的一次尝试。运行中可能尚无 `outcome`。`attempts` 以尝试编号的十进制字符串为键，包含已投影的所有尝试。以下详情片段中，同一任务第一次失败，第二次成功。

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

### 典型调用流程

```text
POST /api/v1/orchestrate/search  →  调用方检查 TopN 结果
                 │
         ┌───────┴─────────────────┐
         │ 选择已有工作流           │ 没有可用工作流
         │                         ▼
         │          POST /api/v1/orchestrate/intent
         │          生成并保存，读取成功响应 data.id
         └──────────────┬──────────┘
                        ▼
GET /api/v1/orchestrate/execute/{psop_id}  →  SSE 执行指定流程
                        │
                        ▼
GET /api/v1/executions  →  从记录列表获取 execution_id
                        │
                        ▼
GET /api/v1/executions/{execution_id}  →  查询执行详情
```

若接受系统直接选择已有流程，可调用 `POST /api/v1/orchestrate/execute`，只传 `task`；它不是生成与执行的组合接口，无匹配时按第 4 节处理 SSE 错误。生成接口与执行接口分别受各自配额、认证及模型可用性约束，生成成功不保证执行成功。

## 前端内部接口补充

以下路径使用 `/rest/v1/orchestrate`，不是 `/api/v1`。遵循浏览器会话及允许的内部身份策略；AgentCard 写操作需要管理员权限。

| 方法 | 相对路径 | 入参与结果 |
| --- | --- | --- |
| GET | `/solution-packages` | 列出已保存方案包 |
| GET / DELETE | `/solution-packages/{pdf_filename}` | 获取/删除指定方案包，不存在返回 404 |
| POST | `/generate-psop` | 统一生成入口：PDF 使用 multipart `source=spg_pdf`；意图/PreFlow 使用 JSON；见第 1、2 节 |
| PUT / DELETE | `/agent-cards/{organization}/{name}` | 管理员注册中心代理；PUT 卡片名称/组织必须匹配路径 |
| GET | `/dispatch` | 必填 intent、agent_name，可选 lang；返回单个已注册 Agent 的 SSE |
| GET | `/role-catalog` | 可选精确 `catalog_version`；返回已配置发布的已批准角色/技能显示投影 |
| POST | `/role-execution/preview` | 角色执行只读预览；请求、响应与错误码见 [REQ74 角色执行契约](REQ74角色执行预览与执行接口契约.md) |
| POST | `/role-execution/execute` | 携带确认摘要执行角色工作流（SSE）；见 [REQ74 角色执行契约](REQ74角色执行预览与执行接口契约.md) |
| POST | `/generate-from-intent` | `user_intent`、可选 `workflow_name`、`binding`（默认 `instance`）和仅角色模式可用的 `catalog_version` |
| POST | `/generate-from-preflow` | `preflow`、相同生成选项；`agent_cards` 可选，实例模式省略时从注册中心读取卡片 |
| GET | `/auth/plugins` | 读取当前账号的 `disabled_plugins` 与 `stored` |
| PUT | `/auth/plugins` | 提交 `{"disabled_plugins":["execution-center"]}`；返回保存后的值与 `stored: true` |
| POST | `/auth/change-password` | 修改当前账号密码；被要求强制改密的账号需先完成 |
| GET / POST | `/registry/{resource}` | 注册中心白名单代理：GET 读取卡片、公钥、管理列表、审核轨迹、操作日志与健康信息；POST 允许语义查询，卡片注册（`agent-cards`）与审核操作（`publish`、`reject`、`unpublish`、`deprecate`）仅限管理员 |

名称中的空格等必须逐路径段 URL 编码；不存在删除全部方案包的 `DELETE /solution-packages`。沙箱接口见第 8 节。

`disabled_plugins` 每项需匹配 `^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$`，最多 256 项且不可重复；配置按账号保存，空列表表示显式启用全部插件，只影响 Portal 界面展示，不改变后端能力。`/registry/{resource}` 仅转发 `agent-cards`、`agent-cards/{organization}/{name}`、`keys`、`agent-cards/manage`、`agent-cards/{organization}/{name}/review-status`、`operation-logs`、`agents/health`、`agents/health/history`、`agents/health/stream`、`agent-cards/semantic-query` 与 `agent-cards/{organization}/{name}/{action}`；未列出的资源返回 404，管理类操作要求管理员（403）。POST 必须是同站 JSON（跨站请求返回 403，非 JSON 返回 415）；上游不可用或返回非 JSON/非事件流时返回 502。
