# PrivateGPT Windows 开发说明

这个仓库是 `zylon-ai/private-gpt` 的个人 fork，当前开发分支是
`feat/customerops-ai`。项目目标是在成熟的 PrivateGPT 平台上增加企业客服与
工单 Agent，而不是重新写一个教程项目。

## 已准备好的环境

- 项目目录：`D:\shangguigu\private-gpt`
- 项目解释器：`D:\shangguigu\private-gpt\.venv\Scripts\python.exe`
- Python 版本：3.11.15（项目要求 `>=3.11,<3.12`）
- 默认运行数据目录：`D:\shangguigu\private-gpt-runtime\mock`
- 已安装核心、测试、Celery 和 Ruff 依赖
- 已下载 NLTK 文本处理资源

不要使用 `C:\Program Files\Python313\python.exe` 运行本项目，也不要把外层
`D:\shangguigu\.venv` 选成 PyCharm 的项目解释器。

脚本默认把运行数据放在仓库父目录的 `private-gpt-runtime` 中。如果以后移动或复制
仓库，可以先设置 `PGPT_RUNTIME_ROOT`，把运行数据放到任意可写目录。

## 重启电脑后的自检

在项目目录打开 PowerShell，执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\windows-smoke-test.ps1
```

看到下面这行就说明完整启动、数据库迁移、Qdrant、工具组件和健康接口都正常：

```text
PrivateGPT 启动成功: GET /health -> 200 {'status': 'ok'}
```

## PyCharm 解释器

打开 `Settings -> Python -> Interpreter -> Add Interpreter -> Select existing`，
选择：

```text
D:\shangguigu\private-gpt\.venv\Scripts\python.exe
```

## 当前 fork 已解决的上游兼容问题

1. Celery 在 Windows 缺少 `fcntl` 时，接口路由不再连带丢失 `Task` 数据模型；
   只安装核心依赖、完全没有 Celery 时也能正常导入和启动。
2. Windows 明确按 UTF-8 读取打包的网页文件，不再误用 GBK。
3. 本地 Qdrant 只打开一个存储客户端；同步和异步接口通过同一把锁串行访问，
   不再通过删除 `.lock` 文件绕过独占锁，也避免 SQLite 跨线程竞争。远程 Qdrant
   仍保留官方同步、异步双客户端。

## 开发检查

运行 Windows 兼容测试和 CustomerOps 业务测试：

```powershell
.\.venv\Scripts\python.exe -P -m pytest .\tests\compat .\tests\customerops -q -p no:cacheprovider
```

检查本次改动的 Python 代码：

```powershell
.\.venv\Scripts\ruff.exe check private_gpt scripts tests\compat tests\customerops
```

真正部署或需要并发访问时，应运行独立的 Qdrant Server，并通过
`PGPT_QDRANT_URL` 连接；本地 Qdrant 适合当前单机开发与测试。

## CustomerOps 业务扩展

CustomerOps MCP 的工具、安全审批、启动方法和聊天请求示例见
[CUSTOMEROPS.md](CUSTOMEROPS.md)。重启电脑后也可以单独检查这条业务链：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\customerops-smoke-test.ps1
```
