# 发布平台技能调用说明（给齐心 MCP）

本文给齐心 MCP 网关对接发布平台时使用。人在齐心侧用 AD 登录，MCP 用换票接口换成发布平台自己的登录令牌，再以这个人的身份调用技能。

不要把 AD 密码传到发布平台。不要在日志、工单或对话里打印完整令牌。

接口状态：

| 接口 | 状态 |
|------|------|
| `POST /mcp/tools/list`、`POST /mcp/tools/call` | 已提供。调用方需持有发布平台用户令牌 |
| `POST /mcp/token` | 已提供。发布平台进程需配置 `MCP_TOKEN_JWKS_URL` 和 `MCP_TOKEN_AUDIENCE`，缺一项时该接口返回 503 |

发布平台地址记为 `{发布平台}`，例如 `https://pekaflow.example.com`。齐心网关按环境取公钥：

| 环境 | JWKS |
|------|------|
| 测试 | `https://mcp-uat.qx.com/.well-known/jwks.json` |
| 生产 | `https://mcp.qx.com/.well-known/jwks.json` |

`aud` 以齐心管理台为这个应用登记的系统码为准，发布平台配置同一个值。下文用 `pekaflow` 举例。

---

## 1. 调用怎么落在人身上

换票成功后的 `access_token` 是这个 AD 短账号在发布平台里的登录令牌。后面的列表和调用都带这张令牌，平台按这个人做权限判断，审计也记这个人。

发布平台用户表里的 `username` 必须等于票里的 `sub`（AD `sAMAccountName`）。没有这个人、或账号已禁用，换票失败，不会自动建号。

这个人没有某条流水线的执行权时，发布和回滚会被拒绝。可以改走权限申请，等发布平台里有审批权的人通过后再调。

生产流水线即使创建成功，也按平台规则进入待审批，不会因为调用来自 MCP 就跳过审批。

---

## 2. 换票

`POST {发布平台}/mcp/token`

齐心在用户完成 AD 登录后调用。发布平台只验齐心签发的短 JWT，再签发自己的登录令牌。

### 请求

| 项 | 约定 |
|----|------|
| 方法 | `POST` |
| Header | `Authorization: Bearer <换票JWT>` |
| Body | 可为空 JSON `{}` |

换票 JWT 校验通过后应类似：

```json
{ "iss": "mcp", "aud": "pekaflow", "exp": 1732435200, "sub": "yongjiang.lin" }
```

| 字段 | 要求 |
|------|------|
| 算法 | RS256，公钥用对应环境的 JWKS |
| `iss` | 必须等于 `mcp` |
| `aud` | 必须等于管理台登记的系统码 |
| `sub` | AD 短账号，原样对照发布平台 `username` |

### 成功响应

HTTP 200，正文是下面这一层，不再套 `{code, message, data}`：

```json
{
  "access_token": "<发布平台登录JWT>",
  "token_type": "Bearer",
  "expires_in": 86400
}
```

`expires_in` 是秒，等于发布平台「登录 Session 过期时间」。默认 1 天，即 `86400`。过期或业务接口返回 401 时，再调一次换票。

### 失败

| HTTP | 情况 |
|------|------|
| 401 | 没有 Bearer、验签失败、`iss` 或 `aud` 不符、令牌过期 |
| 403 | `sub` 在发布平台没有对应的启用用户，或账号已禁用 |
| 503 | 发布平台未配置 `MCP_TOKEN_JWKS_URL` 或 `MCP_TOKEN_AUDIENCE`，换票未开通 |

失败正文：

```json
{ "code": 401, "message": "换票令牌无效", "data": null }
```

日志可以记 `sub`，不要记 `access_token` 或换票 JWT 全文。

平台若开启了双因子，换票仍签发正式会话。齐心侧已经完成 AD 登录，MCP 调技能时不再要 Authenticator 验证码。

---

## 3. 技能列表与调用

两个接口都要求：

```http
Authorization: Bearer <第 2 节返回的 access_token>
Content-Type: application/json
```

令牌无效或过期时 HTTP 401。账号被禁用后，同一张未过期的令牌也会被拒绝。

### 3.1 列出技能

`POST {发布平台}/mcp/tools/list`

正文可为空对象 `{}`。

成功 HTTP 200：

```json
{
  "tools": [
    {
      "name": "list_pipelines",
      "description": "……",
      "inputSchema": { "type": "object", "properties": {} }
    }
  ]
}
```

列表是技能目录，不按这个人的项目权限裁剪。看得到名字不代表调得成功。

### 3.2 调用技能

`POST {发布平台}/mcp/tools/call`

```json
{
  "name": "list_pipelines",
  "arguments": { "keyword": "订单" },
  "user_confirmed": false
}
```

| 字段 | 说明 |
|------|------|
| `name` | 技能名，与列表里的 `name` 一致 |
| `arguments` | 该技能的参数。没有参数时传 `{}` |
| `user_confirmed` | 回滚等会改线上状态的高风险技能必须为 `true`。未确认时 HTTP 400，不会执行 |

成功或业务拒绝多数是 HTTP 200：

```json
{
  "content": [{ "type": "text", "text": "{'release_id': 18, 'status': 'queued'}" }],
  "isError": false
}
```

`text` 是技能返回值的字符串。`isError` 为 `true` 时，技能拒绝了这次调用（例如没有执行权、缺参数、流水线对不上），**没有改线上状态**。把 `text` 里的原因原样告诉用户，不要换一个技能重试同一件事。

权限或参数在进入技能前就被拦住时，HTTP 是 4xx，正文为：

```json
{ "code": 403, "message": "无权限：对流水线 #12 发起发布", "data": null }
```

| HTTP | 含义 |
|------|------|
| 400 | 参数不合法，或高风险技能没有 `user_confirmed: true` |
| 401 | 令牌无效、过期，或账号已禁用 |
| 403 | 这个人没有该操作的权限 |
| 404 | 流水线、发布单不存在 |

---

## 4. 建议的调用顺序

先查清对象，再提交申请或触发动作。信息不够时把技能返回的候选列表交给用户选，不要猜 `pipeline_id` 或 `release_id`。

```text
list_projects / list_pipelines / get_release_status
        │
        ├─ 没有执行权 → apply_* 提交申请 → 等审批通过
        │
        ├─ 发布 → create_release（用户已确认要发）
        ├─ 回滚 → rollback，且 user_confirmed=true
        └─ 审批生产发布 → propose_approve 只生成确认卡，真正通过仍在发布平台页面完成
```

名称以 `propose_` 开头的技能只生成确认卡，**不会**发布、回滚或改权限。MCP 要真正发起发布或回滚时，使用第 5 节的直调技能。

---

## 5. 发布、回滚、权限申请、授权

以下调用都使用第 2 节换到的、对应当前人的 `access_token`。

### 5.1 先定位流水线

`list_projects`：参数 `keyword` 可选。

`list_pipelines`：参数 `project`、`env`（`prod` / `test` / `uat` / `staging` / `dev`）、`keyword` 可选。

返回里若有多条候选，停下来让用户选定一条，再用该条的 `id`。

增量包流水线如果步骤里的清单还是占位，发布时必须带 `deploy_manifest`（一行一个相对路径或通配符，如 `bin/*.dll`）。不带清单时平台拒绝发布，不会打成全量包。

### 5.2 权限申请

没有执行权时提交申请。申请只是送审，通过后才生效。

整项目：

```json
{
  "name": "apply_project_execute",
  "arguments": {
    "project_id": 3,
    "reason": "需要发布订单服务",
    "actions": ["read", "execute"]
  }
}
```

某个环境分组下的全部流水线用 `apply_group_execute`（`group_id` 或 `project_id` + `env`）。只有一条流水线用 `apply_pipeline_execute`，`pipeline_id` 必填。

用户点名要某个项目角色时用 `apply_project_role`（`role_id` 或项目名 + 角色名），不要改写成流水线动作申请。

`actions` 不传时按查看 + 执行送审。可填 `read`、`execute`、`update`、`delete`、`approve`。

成功时 `isError` 为 `false`，返回里有 `application_id` 和「这是送审，通过后才生效」的说明。查进度用 `list_my_access_applications`。申请人撤回未通过的单用 `cancel_access_application`。

### 5.3 发布

用户已经明确要发，并且这个人有该流水线执行权时：

```json
{
  "name": "create_release",
  "arguments": {
    "pipeline_id": 12,
    "version": "1.2.3",
    "strategy": "rolling",
    "deploy_manifest": "bin/*.dll\nAreas/"
  },
  "user_confirmed": true
}
```

| 结果 | 含义 |
|------|------|
| `status` 为 `queued` | 已入队并尝试启动。测试、开发等不需要审批的分组走这里 |
| `status` 为 `pending` | 已创建，停在待审批。生产以及分组要求审批的环境走这里，MCP 不要再调一次发布 |
| HTTP 403 或 `isError: true` | 没有执行权或流水线不能发。把原因交给用户，需要权限时改走 5.2 |

操作人是令牌对应的用户，触发来源记为 AI。

`run_pipeline` 用于在一条已经在跑的发布里启动子流水线，需要父发布上下文。普通「把某某发到某环境」用 `create_release`。

`propose_release` 只返回确认卡，MCP 收到卡片不会让流水线跑起来。

### 5.4 回滚

先用 `get_release_status` 或用户给出的单号确认 `release_id`。回滚会把已成功的发布退回上一版。

```json
{
  "name": "rollback",
  "arguments": { "release_id": 88 },
  "user_confirmed": true
}
```

`user_confirmed` 不是 `true` 时，接口直接 400，不执行。这个人没有该流水线执行权时 403。

`propose_rollback` 只出确认卡，不回滚。停掉正在跑的发布用页面上的取消，或技能 `propose_cancel`（同样只出卡）。回滚不是取消。

### 5.5 授权（审批别人的权限申请）

待审列表：`list_pending_access_applications`。只有本来就能在发布平台审批这张单的人，用他自己的令牌才能看到并处理。

`propose_review_access` 的参数是 `application_id`、`approved`、`comment`。它只生成确认卡，**不写入权限**。通过或驳回仍要审批人在发布平台页面上确认。MCP 不要把「卡片已返回」说成「权限已开通」。

生产发布的通过或驳回同理：`list_pending_approvals` 查看，`propose_approve` 只出卡（驳回必须带 `comment`）。真正放行在发布平台的审批页完成。

---

## 6. 查询类技能

这些不改线上状态，仍要带本人的令牌。没有权限的数据不会出现在结果里。

| 技能 | 用途 | 主要参数 |
|------|------|----------|
| `list_projects` | 项目 | `keyword` |
| `list_groups` | 环境分组 | `project_id` 或项目名 |
| `list_pipelines` | 流水线 | `project`、`env`、`keyword` |
| `get_pipeline` | 一条流水线的步骤 | `pipeline_id` |
| `get_release_status` | 某次发布的状态 | `release_id` |
| `list_failed_releases` | 最近失败的发布 | |
| `diagnose_release` | 失败原因 | `release_id` |
| `get_release_logs` | 发布日志 | `release_id` |
| `list_pending_approvals` | 待这个人审批的生产发布 | |
| `list_agents` | 构建机 | |
| `list_push_nodes` | 能下发文件的部署节点 | `keyword` |
| `list_my_access_applications` | 这个人自己的权限申请 | |
| `list_pending_access_applications` | 待这个人审批的权限申请 | |
| `pm_workbench` | 项目经理工作台摘要 | |

下发文件到节点（`propose_node_push`）依赖用户先在发布平台对话框里上传的附件，MCP 侧没有这批附件时不要调用。

---

## 7. 管理台登记

在齐心 MCP 管理台为发布平台建一个应用：

| 项 | 值 |
|----|----|
| 系统码 `aud` | 与发布平台配置一致，示例 `pekaflow` |
| 换票 URL | `{发布平台}/mcp/token` |
| 换票方法 | `POST`，Header 名 `Authorization` |
| 技能列表 | `{发布平台}/mcp/tools/list` |
| 技能调用 | `{发布平台}/mcp/tools/call` |
| 调用业务接口时带的令牌 | 换票返回的 `access_token`，`Authorization: Bearer …` |

角色和 scope 在齐心侧决定这个人能不能看见发布平台这个应用。看见之后，每一次发布、回滚、申请是否成功，以发布平台按该用户算出的权限为准。

---

## 8. 对接自检

- [ ] 换票不传 AD 密码，只传齐心签发的 Bearer JWT
- [ ] `iss=mcp`、`aud` 与管理台一致，JWKS 用的是当前环境网关
- [ ] `sub` 在发布平台已有启用用户，且 `username` 就是该短账号
- [ ] 成功响应能直接读到 `access_token`，没有再包一层 `data`
- [ ] `POST /mcp/tools/list` 带该令牌能返回 `tools`
- [ ] 用没有执行权的用户调 `create_release`，得到拒绝且没有新的发布单
- [ ] `rollback` 不带 `user_confirmed: true` 时不会执行
- [ ] 生产流水线 `create_release` 后状态为 `pending`，而不是直接跑完
- [ ] `propose_release`、`propose_review_access` 的返回没有被当成已经执行
