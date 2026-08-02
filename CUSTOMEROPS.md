# CustomerOps Agent 业务扩展

CustomerOps 是这个 fork 的第一条真实业务链。它不是独立的教程 Demo，而是通过
PrivateGPT 已有的 MCP 拦截器、工具上下文和 Agent 循环接入主项目。

## 当前能力

- `get_customer`：按客户号或邮箱查询客户。
- `get_ticket_history`：查询历史工单及完整事件时间线。
- `create_ticket`：校验创建请求，只生成 10 分钟有效的审批单。
- `update_ticket`：用 `expected_version` 乐观锁校验更新，只生成审批单。
- `approve_ticket_action`：审批后才执行写操作，并原子记录审计事件。

Agent 默认只能看到前四个工具。`approve_ticket_action` 必须由用户界面或受保护的
后台流程在真人确认后单独调用，不能暴露给自主 Agent。服务端还会校验
`customerops:approve` 权限；即使普通 Agent 绕过工具列表直接发起调用也会被拒绝。
审批人来自服务端验证过的令牌身份，不能由请求参数伪造。

## 工程设计

- SQLite 外键、WAL 和事务保证业务记录与审计事件同时成功或同时回滚。
- `request_id` 唯一约束防止 Agent 重试造成重复工单。
- `version` 乐观锁阻止两个审批覆盖彼此的更新。
- 审批 token 只能使用一次，默认 10 分钟过期。
- MCP HTTP 接口强制 Bearer 认证，普通 Agent 令牌和管理员令牌具有不同权限。
- 本地数据库与 PrivateGPT 核心数据库分离，CustomerOps 可以独立部署成业务
  MCP 微服务；以后替换为 PostgreSQL 不需要改 Agent 工具协议。
- 当前使用项目安装的 `mcp==2.x`，服务端 API 是 `MCPServer`，不是旧教程里的
  `FastMCP`。

## 一键端到端检查

下面的脚本会在后台启动一个内存数据库版 CustomerOps MCP，使用 PrivateGPT
自己的 MCP 客户端发现工具、验证普通 Agent 无法绕过审批权限、申请创建工单、
由管理员身份批准，并确认工单和审计记录已经写入，最后自动停止服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\customerops-smoke-test.ps1
```

成功输出：

```text
CustomerOps MCP 集成成功: 4 个 Agent 工具、人工审批和审计写入均正常
```

## 启动可持久化开发服务

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-customerops-mcp.ps1
```

如果当前终端没有设置令牌，启动脚本会生成两个随机令牌并显示一次：Agent 令牌
用于 PrivateGPT 的 MCP 配置，管理员令牌只交给人工审批后台。重启服务会重新生成；
也可以在启动前自行设置 `CUSTOMEROPS_AGENT_TOKEN`、`CUSTOMEROPS_ADMIN_TOKEN` 和
`CUSTOMEROPS_ADMIN_SUBJECT`。这套静态令牌只用于本机开发；实际部署应接入公司的
OAuth/SSO 身份系统和密钥管理服务。

如需改变数据库等运行数据的位置，可在启动前设置 `PGPT_RUNTIME_ROOT`。

- MCP 地址：`http://127.0.0.1:8091/mcp`
- 健康检查：`http://127.0.0.1:8091/health`
- 数据库：`D:\shangguigu\private-gpt-runtime\customerops\customerops.db`
- 按 `Ctrl+C` 停止。

## PrivateGPT 聊天请求配置

请求中的字段名必须是 `allowed_tools`。上游源码示例里曾写成
`enabled_tools`，那不是当前配置模型的真实字段。

```json
{
  "model": "your-tool-calling-model",
  "messages": [
    {
      "role": "user",
      "content": "查询 CUS-1001 的历史工单；不要直接执行写操作。"
    }
  ],
  "stream": false,
  "mcp_servers": [
    {
      "name": "customerops",
      "url": "http://127.0.0.1:8091/mcp",
      "authorization_token": "粘贴启动时生成的 Agent 令牌",
      "tool_configuration": {
        "enabled": true,
        "allowed_tools": [
          "get_customer",
          "get_ticket_history",
          "create_ticket",
          "update_ticket"
        ]
      }
    }
  ]
}
```

## 测试

```powershell
.\.venv\Scripts\python.exe -P -m pytest .\tests\customerops -q -p no:cacheprovider
.\.venv\Scripts\ruff.exe check private_gpt\customerops tests\customerops scripts
```

## 当前边界与下一步

- 当前演示数据是单租户；对外部署前要增加 `tenant_id`、按认证主体做数据授权。
- SQLite 适合本机和单节点演示。审批事务已支持多个数据库连接串行竞争，但生产环境
  应迁移到 PostgreSQL，并增加数据库迁移工具。
- 过期审批目前只会被拒绝，后续应增加定时清理任务和运营监控。
- 本机静态令牌用于证明服务端权限边界，生产认证应替换成公司 OAuth/SSO。
