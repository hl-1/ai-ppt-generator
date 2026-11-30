# AI 工作台

统一入口的实现与接入约定见 [统一 AI 工作台](docs/unified-workbench.md)。

从「新建对话」进入统一 AI 工作台，处理问答、写作、文档、PDF、表格、知识检索与演示文稿；通过输入框「添加」切换能力、模板、转换或批量处理。不同能力的任务保存在同一会话，可以把已完成的结果和文件版本带入下一步。专用编辑器提供“工作台会话”入口返回所属对话。

消息共用轻量执行入口：执行中展示进度，完成后将执行记录折叠到最终回答上方。助手、技能和工具身份放进展开记录。对话保留文件版本、检查结果、预览、变更与撤销操作。

文本阅读支持 TXT、Markdown、Word、PDF、Excel 和 PPTX。扫描 PDF 使用本地 OCR。Excel 公式保留原式，检查最多读取已保存的计算结果。制作完整演示仍可从对话使用 `/codex-ppt` 或 `/baoyu-slide-deck`。

本地文件转换和预览需要 Pandoc、LibreOffice、Poppler 与中文字体。生产 Worker 镜像已包含这些程序，其他服务沿用原有依赖。

## 演示文稿制作

从主题、长文本或 PDF / Word / Markdown 文档生成大纲，通过异步任务生成和编辑幻灯片，
导出可编辑的 PPTX，或使用 Baoyu / Codex PPT 生成整页图片并导出 PPTX / PDF。
两个第三方 Skill 共用独立的 `SKILL_LLM_*`（GPT 文本规划）和 `SKILL_IMAGE_*`（整页生图），
与标准模式的 `LLM_* / IMAGE_*` 分开。后端统一使用 Python，提供 FastAPI API 和 ARQ Worker；
前端使用 React，流程图渲染使用 Node.js 引擎。

Baoyu / Codex PPT 使用独立的内容大纲，仅编辑标题、目标、核心观点、要点和视觉构想。
这两个模式不使用标准模式的固定布局和图库配图规划；
整页构图遵循所选 Skill 的设计资料与风格。旧大纲中的原生规划字段也不会传入图片设计模型。

所有模式均已移除“叙事职责 / 证据形态”分类及其强制重构、布局映射和质量门槛。
页面按目标、要点、来源和视觉意图生成；旧大纲的 `narrative_role / evidence_kind` 字段读取时忽略，
新响应及保存结果不再包含这些字段。原文引用、数据口径、页面容量和 PPTX 导出校验继续执行。

新建演示统一从对话输入框启动：输入 `/baoyu-slide-deck` 或 `/codex-ppt`，
也可在输入框中输入 `/` 后选择 Skill。制作内容、视觉风格和页数在对话中逐项确认，
汇总制作方案后，点击“确认方案，继续”才启动生成任务。
选择“先建议页数”时，先建议页数、拆分理由与简短结构；用户可继续调整，
点击“确认方案并生成大纲”后才启动详细大纲任务。固定页数在确认制作方案后直接生成大纲。
详细大纲仍可编辑，确认后再生成 PPT。Baoyu 页数范围为 5–30 页，Codex PPT 为 5–80 页；
旅游规划按行程和已核实资料拆页。

文字或主题输入可直接粘贴公开网页 URL，或附上“提取网页内容并整理成 PPT”的要求。
生成大纲前复用现有 Firecrawl 配置提取正文，保存为可追溯的项目材料，再进入所选生成方式；
已有网址草稿重新生成时也会补齐正文。抓取失败会显示原因，不需要额外的界面授权。
每次输入最多 5 个链接，每个网页沿用现有抓取器的 12,000 字符上限，重新生成复用已保存正文。

## 项目结构

```text
ai-ppt-generator/
├── backend/                # Python API、Worker、迁移和测试
├── frontend/               # React 前端
├── shared/                 # 版本化技能、跨端设计规则、主题、布局和样例
├── tools/diagram-engine/   # Python 后端调用的 Node.js 流程图引擎
├── scripts/                # 初始化、启动、停止、重启和检查
├── ops/                    # 历史开发 Compose，本机共享中间件不从此启动
├── deploy/                 # 全部生产配置、Dockerfile、环境模板
├── docs/                   # 当前文档及 archive/ 历史记录
├── .local/                 # 本地运行数据、日志、报告、截图和缓存
├── .env                    # 本地 Compose 变量，Git 忽略
└── Makefile                # 常用命令
```

后端应用按 `api / core / infrastructure / modules / engine / worker` 组织，
业务模块包括任务执行、认证、项目、大纲、幻灯片、媒体和旅行。技能由
`shared/skills/` 注册，支持有预算的工具循环、持久化任务、取消、恢复和编辑提案。
实现与回退方式见 [Skill 与任务架构](docs/skill-agent-refactor.md)。目录职责见
[架构说明](docs/architecture.md)。

## 快速开始

需要 Python 3.12+、uv、Node.js 22+ 和 Docker Compose v2。在根目录执行：

```bash
python3 scripts/dev.py init
make install
make fonts
# 编辑 backend/.env，填写模型与外部服务配置
make up       # 检查既有项目 PostgreSQL 与共享 Redis
make migrate  # 显式应用数据库迁移
make start
```

前端：`http://localhost:39173`；API：`http://127.0.0.1:39800`。
后台日志位于 `.local/logs/`。使用 `make stop` 停止本项目管理的服务，
`make restart` 同时重启 API、Worker 和前端。

执行中的任务提供“强制终止”按钮，单击即终止本项目当前生成任务及其子任务，
清除对应排队作业并封锁旧任务的重试和自动恢复。每个生成作业在独立进程中执行；
终止时冻结并清理整个进程树，包括另建会话的视频提取进程，确认退出后才返回成功。
API、前端与其他项目任务继续运行，已保存的内容和图片版本保留。
这能切断本地请求并阻止后续 Token 消耗；第三方已接收的请求是否继续执行或计费，
取决于服务商的取消能力，应用无法保证远端立即停止计费。

共享中间件由相邻的 `dev-infra/` 管理。本地复用 PostgreSQL 39432 和共享 Redis 16379/15，
应用命令不会创建或停止中间件。共享服务需启动时，在 `dev-infra/` 按其文档执行 `make dev`。
需要分别调试时，在连接检查和迁移后运行
`make dev-api`、`make dev-worker`、`make dev-web`。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `make test` / `make lint` | Python 测试和代码检查 |
| `make build-web` | 前端类型检查和生产构建 |
| `make check` | 后端检查、测试与前端检查、构建 |
| `make gen-api` | 从 OpenAPI 更新前端接口类型 |
| `make regression` | 固定语料的可编辑性、排版和主题回归 |
| `make prod-config` | 校验生产 Compose 配置 |

## 生产部署

生产配置集中在 [deploy/](deploy/README.md)：

```bash
docker compose --env-file deploy/.env.production -f deploy/docker-compose.prod.yml up -d --build
```

首次部署请按 [部署说明](docs/deployment.md) 准备环境变量、证书和入口网络。

## 文档

- [架构与依赖](docs/architecture.md)
- [统一 AI 工作台与能力接入](docs/unified-workbench.md)
- [Skill、任务恢复与迁移回退](docs/skill-agent-refactor.md)
- [Baoyu / Codex PPT 图片式生成与配置](docs/image-deck-skills.md)
- [多智能体架构、运行与回退](docs/multi-agent-architecture-preview.md)
- [通用 RAG、Agent 自动取材与多格式知识库](docs/rag-integration-preview.md)
- [多智能体验证记录](docs/multi-agent-validation.md)
- [安装、开发、调试和测试](docs/development.md)
- [配置位置与读取顺序](docs/configuration.md)
- [当前生产部署](docs/deployment.md)
- [历史功能说明与实施记录](docs/archive/README-before-restructure.md)

原生正文和图片式生成默认使用五类角色协作：总控、资料、内容、设计、审核。`MULTI_AGENT_ENABLED=false` 可切回新任务的单 Agent 默认路由；已有任务按保存的执行协议恢复。任务中心和图片工作台可查看角色进度、审核与修复记录。

普通对话、文档、表格与演示任务已共用 Agent 自动取材：按需查找本人已有资料，承接同会话成果，直接输出自然回答与文件。实际搜索和读取复用折叠执行记录，来源关系保留在后台；无需先进入知识库或加载 RAG Skill。
