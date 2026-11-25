# Skill 与任务执行架构

2026-11-25：新增默认 ReAct 多智能体执行器 `multi-react-v1`，覆盖图片大纲、确认后内容准备、原生与图片生成。协调 Agent 通过真实工具创建专业任务；各角色按需加载冻结 Skill，并根据工具结果决策。旧执行器继续恢复历史任务。详见 [ReAct 实施说明](react-multi-agent.md)。下文固定阶段说明适用于兼容执行器。

后端统一为 Python FastAPI + ARQ + LangGraph。React 负责编辑器，Node 继续负责流程图几何计算。
技能是应用实际加载的任务规范，领域校验、权限、页面锁和 PPTX 导出检查仍在代码中执行。

## 技能与执行

`shared/skills/catalog.json` 注册十二类技能，子目录中的 `SKILL.md` 提供工作说明。
每类技能声明版本、允许工具、依赖技能和输出类型。任务创建时保存完整技能及依赖内容和 SHA256，运行和恢复使用保存的版本。
修改技能文件只影响新任务，需要重启进程清除技能缓存。

| 技能 | 执行入口 | 结果 |
| --- | --- | --- |
| outline-planning | 来源检索、现有大纲 Graph、结构检查 | 等待确认的大纲草稿 |
| slide-writing | 已确认大纲；默认进入多角色工作流 | 已审核候选统一发布或逐页失败说明 |
| slide-editing | 有预算的模型与工具循环、候选副本、领域校验 | 可逐块应用的差异提案 |
| flowchart-generation | 来源解析、结构化图生成、拓扑与布局检查 | 可编辑节点、连线、布局和来源引用 |
| deck-review | 原有整稿质量检查；协作模式增加模型审核 | 逐页问题与导出条件 |
| material-research | 项目来源快照、可选 Firecrawl | 带引用或 URL 的检索结果 |
| visual-assets | 大纲配图计划、图库检索 | 计划与候选图片，用户选择后应用 |
| travel-planning | 原有旅行查询及规划引擎 | 版本化旅行资料及待核实项 |
| baoyu-slide-deck / codex-ppt | 独立内容、视觉计划、生图及审核角色 | 图片式页面、版本与讲稿 |
| slide-content | 内容角色，输出无几何布局的草稿 | PageContentDraft 或图片文案 |
| slide-design | 设计角色，消费明确内容版本 | 布局、素材或图片候选 |

通用入口允许模型在本次技能的工具白名单内选择步骤，默认最多四轮；流程图任务最多六轮，页面编辑最多八轮，容纳检索、解析、生成、两类校验和参数修复。旧大纲、正文、旅行入口直接执行其确定的领域工具，保留原有行为和 SSE。
页面编辑的工具循环从生成器中抽出，所有工具返回结构化成功/错误结果，参数错误可以修复，工具异常会恢复候选副本。
来源材料、网页和工具结果只作为数据，不能改变任务指令、工具权限或应用页面的权限。

### 流程图技能与工具

流程图规则集中于 `shared/skills/flowchart-generation/SKILL.md`，正文和编辑技能声明依赖，
模型工具位于 `backend/app/modules/agents/flowchart_tools.py`。解析、ELK 布局和原生 PPTX 导出继续复用领域引擎。

| 工具 | 输入 | 结果 |
| --- | --- | --- |
| parse_flowchart | 来源引用、图序号 | 原始 Mermaid 的节点、连线、方向和来源 |
| generate_flowchart | nodes、edges、source_refs、direction；编辑时指定 block_id 或 after_block_id | 经结构和布局检查的 diagram 候选 |
| validate_flowchart | 当前候选或页面中的 block_id | 来源引用、节点/连线数量、错误或可读性提示 |

独立任务可在任务中心选择“生成流程图”，使用 `flowchart-generation` 创建任务，结果支持 SVG 预览。
`S1:1` 引用任务快照中的项目材料，`U1` 引用当前用户要求，编辑时的 `P1` 引用修改前页面。
解析已有图时保留结构化节点 ID，不从派生 Mermaid 重新分配页面 ID。
工具拒绝重复节点、重复边、无效端点、断开的图，以及未知来源；复杂关系会检查原始图或材料中的关系依据。
此检查属于拓扑和来源规则检查，不能证明每条连线的业务语义，仍需审阅提案。

页面编辑可替换已有流程图，灵活布局还支持将未锁定块转换为流程图或在锚点后新增图。
候选在用户应用前不写入页面；应用与恢复复用服务端提案、版本、块锁及最终版面检查。
`DiagramPatch` 仅传内容，Mermaid 和最终布局由服务端重算。导出使用原生节点和连接线，可在 PowerPoint 中继续编辑。

以下为此前流程图专项的历史验证，不代表本次多智能体真实模型验收：专项回归 146 项通过；后续执行预算与快照调整也已通过相关回归。
真实模型已完成独立任务、页面提案、应用与导出，样例保留 5 个原生节点和 5 条原生连线。
验收记录位于 `.local/reports/flowchart-smoke.json`，导出样例为 `.local/reports/flowchart-smoke.pptx`，
界面截图为 `.local/reports/flowchart-ui-verified.jpg`。临时账号、项目、上传对象与任务缓存已清理。

每次模型请求前预留调用次数与 Token 预算；收到供应商用量后校正。无供应商用量时保留估算预留值。
默认单任务耗时上限 900 秒、工具上限 48 次。正文任务的模型与 Token 预算按页数扩展。
达到预算上限不会绕过领域校验；可用提案会带 `budget_exhausted` 状态保存。
事件和步骤只保存动作摘要，不保存模型内部思考；恢复检查点保留执行所需的工具消息、候选副本和已消费预算。

## 多角色生成工作流

`MULTI_AGENT_ENABLED=true` 时，新原生正文和图片式生成使用 `multi-v1`，五类角色配置位于 `shared/agents/`。
子任务通过版本产物交接，根任务等待时退出 Worker；任务级租约、共享预算和 outbox 负责恢复。
原生候选通过独立审核和最多两轮定向修复后，一次事务发布；图片式保留逐页流水线及一次局部修复。
`deck-review / slide-content` 当前为 1.1.0，`slide-design` 为 1.2.0，注册表有 12 类 Skill、29 个去重能力名称；
`plan_sample_slide` 支持一次规划代表样张，之后仍经过独立审核。
新图片任务先独立校验全部目标文案与来源，再生图及检查画面；内部来源编号从上屏文案、讲稿及实际生图请求中过滤，证据仍在后台保留。文本与图片分别使用并发额度，待确认请求的界面显示暂停并冻结生成计时。
完整行为、API、迁移与验证见 [多智能体实现说明](multi-agent-architecture-preview.md)。

以下恢复机制描述保留的 single-v1 执行器；multi-v1 不持有贯穿模型请求的项目 advisory lock。

## 持久化与恢复

原任务层包含六张表：`agent_conversations`、`agent_messages`、`agent_runs`、`agent_steps`、`agent_artifacts`、`agent_events`。多角色执行另外增加依赖、派发 outbox、调用账本和决定四张表。
补充要求放在 `projects.instructions` 和对话消息中，不作为普通来源文本。指令也参与大纲输入指纹。
历史中已有的“补充要求”来源不自动删除或重分类，避免改变既有材料的含义。

任务与首条事件先提交到 PostgreSQL，再派发到 ARQ。兼容入口的领域任务标识与任务记录在同一事务提交。
Worker 启动和每 30 秒扫描超过 30 秒没有更新的 queued/running 任务，补发队列消息。
每个项目使用 PostgreSQL 会话 advisory lock 保证只有一个 Agent 执行者，连接丢失即停止执行。
两秒一次的心跳检查取消标记、锁连接并更新运行时间。重复入队会检查终态并退出。

编辑每次完成工具后提交候选检查点，恢复不重复已提交的候选修改；只读外部请求在进程异常时可能重放。
大纲和正文复用原有任务标识、页面唯一键和保存校验，正文恢复跳过已完成页面。
旅行恢复在同一资料版本内重新查询未完成的工作，外部接口请求可能重放。
手动重试创建新任务并引用当前输入版本；自动恢复保留原任务和已消费预算。

数据库事件序号是 SSE 重放依据。事件提交后才可被读取；SSE 从 PostgreSQL 按序读取，支持 `after_seq` 与 `Last-Event-ID`。
前端以服务端任务和提案为准，轮询恢复运行状态，localStorage 只保留旧对话缓存。

提案应用按项目、提案、页面顺序加行锁，核对 revision，只从服务端提案读取内容。
每次应用将页面更新、幂等回执和事件一并提交。重复 request_key 返回同一回执；相同 key 换内容返回 409。
外部人工更新造成版本变化时要求重新生成提案；锁定块始终受保护。逐块应用后再次执行页面结构校验。

## API

下表为兼容接口。协作模式另外提供 children、artifacts、decisions，任务列表默认只返回根任务；multi 重试补做失败节点。

所有接口位于 `/api/v1/projects/{project_id}` 下并验证项目所有权：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST / GET | `/agent-runs` | 创建或查询最近 100 条任务 |
| GET | `/agent-runs/{run_id}` | 状态、结果、用量与进度摘要 |
| GET | `/agent-runs/{run_id}/events` | 按序号重放 SSE |
| POST | `/agent-runs/{run_id}/cancel` | 请求取消 |
| POST | `/agent-runs/{run_id}/retry` | single 创建新任务；multi 补做失败阶段 |
| GET | `/conversation/messages` | 最近 200 条服务端消息 |
| GET / POST | `/instructions` | 独立补充要求 |
| POST | `/proposals/{proposal_id}/apply` | 应用或恢复所选块 |
| POST | `/proposals/{proposal_id}/dismiss` | 持久化放弃提案 |

创建、重试、指令、应用均携带 `request_key`。旧 API 路径和返回结构继续可用，提案响应只增加可选字段。

## 本地环境

应用启动使用 `scripts/local_backend.py`，不再使用 `.local/runtime/local_launch.py` 的 AST 覆盖。
本机继续使用已有项目 PostgreSQL `127.0.0.1:39432` 和共享 Redis `127.0.0.1:16379/15`。
共享中间件由 `../dev-infra` 管理；应用启动、退出和测试不会创建、重启或停止这些服务。

启动器优先读取 `dev-infra/projects/aippt.env` 的 Redis 配置；现有共享凭据保留兼容回退，密钥不写入仓库。
可通过 `AIPPT_DEV_INFRA` 指定共享目录，进程显式环境变量优先。数据库继续采用项目本地配置。
本地 Redis Key 和 channel 保留现有 `aippt:*`，包含 ARQ 的 job/result/retry/abort/in-progress/health-check。
ARQ 0.28 的内部键适配集中在 `infrastructure/redis/namespace.py`，依赖固定为 0.28.0；升级必须重新验证内部键。

`make up` 只检查既有连接，`make down` 只停止本项目应用进程。
`make migrate` 显式执行迁移，`make restart` 检查本项目队列空闲后重启 API 39800、Worker 和 Web 39173。

## 验证与回退

原任务层迁移 `a7b8c9d0e1f2` 在 `9e0f1a2b3c4d` 后追加表和字段；当前多角色迁移 `e1f2a3b4c5d6` 在 `d0e1f2a3b4c5` 后追加，不改写旧迁移。
应用业务库前先使用 `pg_dump -Fc` 备份，并在现有 PostgreSQL 创建独立测试库验证完整迁移。
备份位于 `.local/backups/`，不作为日常清理对象。

测试入口：`backend/.venv/bin/python scripts/test_local.py [pytest 参数]`。
它为每次运行创建随机 `aippt_test_*` 数据库和 `aippt:test:*` Redis 命名空间，结束时只清理本次资源。
默认测试兼容入口，`tests/test_agents.py` 显式启用新任务层，覆盖恢复、预算、并发去重、权限、取消、重放、补发、提案应用/放弃和修复候选保留。
共享 Redis 上验证真实 ARQ 入队、Worker、结果读取与取消，使用本次测试命名空间。
直接运行 pytest 前必须显式设置独立 DATABASE_URL 和 REDIS_PREFIX。

后端回退：设置 `AGENT_RUNS_ENABLED=false` 后重启 API/Worker；前端设置 `VITE_AGENT_RUNS_ENABLED=false` 后重新构建或重启。
回退前等待活动 Agent 任务完成或取消。保留新增表和指令列以便再次启用；日常回退不执行 destructive downgrade。
生产若原来使用未加前缀的 Redis 键，部署时保持 `REDIS_PREFIX=`，API 和 Worker 必须使用一致配置；更换前缀前须排空队列并规划数据迁移。

当前多智能体改造的验证、真实供应商额度限制与运行结果见 [多智能体验证记录](multi-agent-validation.md)。

以下为此前 single-v1 重构的历史验收：记录在 `.local/reports/agent-smoke.json`。当时默认灵活布局通过真实模型大纲、正文、配图、局部修改和 PPTX 导出。
专项回归 158 项通过；后端 Ruff、前端 Lint 和构建通过。浏览器验证提交后刷新恢复提案、应用后刷新保留已应用状态。
既有固定布局仍可能遇到配图槽位或时间线证据检查失败；失败保留草稿并阻止不合法导出。
完整旧回归为 977 通过、14 失败、3 跳过。其中 12 项非浏览器失败在改造前版本复现，
另 2 项缺少 Playwright Chromium，按本机浏览器约束未安装或启动外部浏览器。
不能将全量结果描述为全部通过。当前字体度量仍有 Noto 字体缺失的估算提示。
