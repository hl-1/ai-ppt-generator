# 目录职责与依赖关系

## 工程顶层

| 目录 | 职责 |
| --- | --- |
| `backend/` | Python API、Worker、数据库迁移、测试和后端专项脚本 |
| `frontend/` | React 编辑器、浏览器渲染和前端校验脚本 |
| `shared/` | 版本化技能，以及前后端共用的主题、布局、排版规则、样例和对齐夹具 |
| `tools/diagram-engine/` | Python 后端调用的 Node.js Mermaid / ELK 流程图引擎 |
| `scripts/` | 工程初始化、启动、停止、重启和检查入口 |
| `ops/compose/` | 历史单机 Compose；当前本机复用共享 Redis 和已有项目 PostgreSQL |
| `deploy/` | 生产 Compose、Nginx、Dockerfile、环境变量模板及本机证书 |
| `docs/` | 当前架构、开发、配置和部署说明；历史记录在 `archive/` |
| `.local/` | 本机日志、报告、截图、缓存、临时文件和运行数据，Git 忽略 |

## Python 应用

后端统一由 Python 实现：FastAPI 提供 API，ARQ 执行异步任务，Alembic 管理数据库迁移，
python-pptx 导出可编辑演示文稿。React 前端与 Node.js 流程图引擎是应用的配套组件。
`modules/agents` 加载 `shared/agents` 的五类角色与 `shared/skills` 的十二类技能，统一工具权限、任务 DAG 和产物持久化，
并调用既有领域 Graph、质量检查和导出流程。详细机制见 [skill-agent-refactor.md](skill-agent-refactor.md)。

```text
backend/app/
├── main.py
├── api/                    # API 聚合、健康检查、公共依赖、SSE
├── core/                   # 配置、统一路径
├── infrastructure/
│   ├── database/           # SQLAlchemy 会话、模型注册
│   ├── redis/              # Redis 客户端、ARQ 队列、事件流
│   ├── llm/                # 模型客户端、适配器、调用契约、模型工厂
│   ├── storage/            # 本地/COS 存储、媒体键和 URL 转换
│   └── providers/          # 图片、天气、地图、网页研究等外部服务
├── modules/
│   ├── agents/             # 技能、工具执行、任务/事件/提案、恢复及 API
│   ├── auth/               # 用户、认证接口、密码和 JWT
│   ├── workbench/          # 统一会话索引、跨能力任务关联、结果参考与时间线
│   ├── documents/          # 文件版本、文档任务、模板、批量及本地文件操作
│   ├── knowledge/          # 多格式资料、固定版本检索、引用回答与范围校验
│   ├── projects/           # 项目、来源管理、输入文档解析
│   ├── outlines/           # 大纲模型、接口、工作流、任务、进度
│   ├── decks/              # 幻灯片接口、编辑、生成、预览、导出编排
│   ├── media/              # 图片搜索、候选、任务、页面配图
│   └── travel/             # 旅行资料、规划、页面与视频提取
├── engine/
│   ├── content/            # 内容/来源模型、规范化、编辑操作、分页
│   ├── layout/             # Flex、卡片、表格、主题和企业排版
│   ├── diagram/            # 流程图规则、样式与 Node.js 引擎适配
│   ├── quality/            # 内容/视觉检查、导出检查、固定回归集执行器
│   └── pptx/               # PPTX 原生对象渲染、回读验证和栅格预览
└── worker/                 # ARQ 任务注册、进程生命周期、重试约定
```

业务模块集中保存自己的 `router`、`schemas`、`models` 和业务编排。复杂的
幻灯片路由继续按编辑、分页、布局、图片和导出拆分到 `decks/router/`。
工作台通过来源索引复用各业务任务，不复制执行器或文件数据。前端入口、混合时间线与接入约定见 [统一 AI 工作台](unified-workbench.md)。
ARQ 的函数名保持 `generate_outline`、`generate_deck`、`generate_preview`、
`generate_slide_images`、`generate_travel_research`，已有任务按这些名字注册。
新原生正文和图片式生成默认通过 `execute_multi_agent_run` 执行多角色 DAG；根任务等待时退出 Worker，子任务以租约、预算与不可变产物交接。
旧任务及独立技能通过 `execute_agent_run` 执行，`reconcile_agent_runs` 同时协调两种协议。详细说明见 [多智能体架构](multi-agent-architecture-preview.md)。

## 依赖约定

- `main` 负责应用创建与资源清理，`api/router.py` 仅聚合业务路由。
- `modules` 调用 `engine` 和 `infrastructure`；跨业务模块的协作使用明确导入。
- 内容、布局、流程图和质量算法不依赖 API 或 Worker。PPTX 渲染通过存储适配器读取媒体。
- 模型工厂位于 `infrastructure/llm/factory.py`，API 和 Worker 使用同一套创建逻辑。
- `worker` 仅保留任务注册、生命周期和重试；业务任务实现放在所属模块。
- `core/paths.py` 是 Python 路径的统一入口，移动模块时避免使用模块深度推导资源位置。
- 来源契约位于 `engine/content/source.py`，文档解析器与内容引擎共同使用。
- ORM 模型由 `infrastructure/database/models.py` 统一注册；API、测试和 Alembic 使用同一注册入口。

保留既有 `/api/v1` 路径、表和迁移历史。技能任务通过追加迁移新增六张表和独立补充要求列；
旧接口保留，前端从服务端任务恢复状态。页面更新继续执行版本、锁定块和结构检查。

## 大纲与布局契约

大纲以标题、目标、核心观点、要点和来源表达页面含义，不再要求填写
`narrative_role` 或 `evidence_kind`。这两个旧 JSON 字段通过 Pydantic 默认的额外字段忽略机制
兼容读取；新 API、模型提示词、任务输入和保存结果均不再输出。字段存于 JSON，不需数据库列迁移，
也不批量改写历史业务数据。分类驱动的 `/outline/pages/{page_id}/fit-evidence` 接口已删除。

原生渲染保留 `page_role`、`visual_type`、布局及实际内容块结构。它们描述可渲染形式，
不再映射到固定叙事角色，也不会因分类缺失而自动添加 KPI、卡片或决策诉求。
来源不足时保留页面视觉意图并报告来源问题，不自动清空视觉或改成定性页面。
图表实际值与来源证据匹配、表格结构、流程拓扑、文字溢出及导出回读检查继续执行。
图片式 Skill 继续使用独立内容契约与自身设计流程。
