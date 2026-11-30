# 安装、启动、调试和测试

## 环境

需要 Python 3.12+、uv、Node.js 22+、npm、Docker Compose v2。
Windows 终端推荐 PowerShell 7。

在仓库根目录执行：

```bash
python3 scripts/dev.py init
make install
make fonts
make up
make migrate
```

`init` 只补充缺失的根 `.env`、`backend/.env` 和本地运行目录。
也可用 `python3 scripts/dev.py install` 完成初始化和依赖安装。
填写 `backend/.env` 中的模型及外部服务凭证后，分别启动：

```bash
make dev-api
make dev-worker
make dev-web
```

API 为 `http://127.0.0.1:39800`，前端为 `http://127.0.0.1:39173`。
PostgreSQL 复用项目既有 39432 实例；Redis 复用共享环境 16379 端口的 DB 15，键前缀为 `aippt:`。
`make up` 只检查连接。共享中间件由 `../dev-infra/` 管理，需要启动时在该目录按其文档执行 `make dev`。
不要使用历史 `ops/compose/` 创建额外 Redis。

也可在根目录使用统一后台管理入口：

```bash
make start
make restart
make stop
```

对应 `python3 scripts/dev.py start|restart|stop`，可从任意工作目录调用脚本的完整路径。
启动检查既有基础设施连接，迁移须提前显式执行 `make migrate`。服务输出保存在 `.local/logs/`，进程记录保存在
`.local/runtime/dev-processes.json`。`stop` 关闭该入口启动的 API、Worker 和 Web；
`make down` 与 `make stop` 一样只停止本项目应用，不停止中间件。
重启和停止前会检查本项目队列是否空闲。独立启动的服务请在原终端停止后再使用后台入口。
Windows 可运行 `scripts/restart.cmd` 或 `pwsh -File scripts/restart.ps1`。

## 检查

```bash
make lint
make test
make build-web
make regression
make check
```

Python 测试固定从 `backend/tests/` 收集。`make test` 使用既有 PostgreSQL 和共享 Redis，
每次创建独立 `aippt_test_*` 数据库和 `aippt:test:*` 命名空间，迁移后运行，结束仅清理本次资源。
可用 `backend/.venv/bin/python scripts/test_local.py tests/test_agents.py -q` 运行专项测试。
不要将直接运行的 pytest 指向业务数据库。现有项目数据库账号需要创建临时测试库的权限。

自动取材专项：

```bash
backend/.venv/bin/python scripts/test_local.py -q tests/test_knowledge_context.py tests/test_document_workflow.py tests/test_workbench.py
cd frontend
node --experimental-strip-types --test tests/agent-activity.test.ts tests/private-knowledge-refs.test.ts
```

专项使用模拟模型和真实隔离数据库验证工具、固定版本、预算、会话原文件、权限撤销及统一执行记录，不调用付费生图。页面验证从 `http://localhost:39173/create` 的普通对话进入，输入“根据之前的资料……”即可验证自动取材；默认不展示来源卡片，展开“用时”查看真实搜索和读取。

测试媒体使用临时目录，避免写入真实媒体存储。固定回归语料在
`backend/regression/corpus/`，执行器在 `app/engine/quality/regression/`。

生成前端 API 类型：

```bash
make gen-api
```

OpenAPI 中间文件写入 `.local/reports/openapi.json`，生成类型写入
`frontend/src/api/schema.d.ts`。

## 旅行与渲染专项检查

旅行视频读取需要系统 ffmpeg 和 Playwright Chromium。以下是该功能依赖的安装说明；
本机界面验收按工作区规则使用 Codex 内置浏览器，不自动安装或启动外部测试浏览器：

```bash
cd backend
uv run python -m playwright install chromium
# Linux Worker:
# uv run python -m playwright install --with-deps chromium
```

语音模型缓存位于 `.local/runtime/video-models/`。模型、Cookie、地图、天气和网页研究的
配置含义见 [configuration.md](configuration.md)。本机 Cookie 放在仓库之外。

在 `backend/` 运行：

```bash
uv run python scripts/smoke_travel_video.py --destination 北京 --platform douyin --output ../.local/reports/video-smoke.json
uv run python scripts/smoke_travel_requirements.py --ui-url http://127.0.0.1:39173
uv run python scripts/check_theme_layouts.py --url http://127.0.0.1:39173
uv run python scripts/dump_diagram_fixture.py
```

旅行及主题检查的默认输出位于 `.local/reports/`。真实 PPTX 栅格预览需要
LibreOffice 和 Poppler，配置 `PREVIEW_SOFFICE`、`PREVIEW_PDFTOPPM`。
修改 Python 生成逻辑后同时重启 API 和 Worker，再重新生成页面验证。

历史功能说明和专项实施记录位于 [archive/](archive/)。
任务表、技能版本、恢复和功能开关见 [skill-agent-refactor.md](skill-agent-refactor.md)。
