# 多智能体架构：实现、运行与验收

> 更新：2026-11-25。文件名保留以兼容已有链接；本文已从设计预览改为实现说明。
> 当前新任务默认使用 `multi-react-v1`：协调 Agent 动态委派，各角色执行 ReAct 工具循环；历史 `multi-v1` 按原流程恢复。具体能力、约束和验证边界见 [ReAct 实施说明](react-multi-agent.md)。以下固定任务图描述为历史 v1/v5 兼容行为。
> 大纲讨论与确认、独立页面编辑、独立流程图和旅行资料查询继续使用现有入口；它们不强制执行全部五个角色。
> 实施前完整设计保存在 [历史设计存档](archive/multi-agent-architecture-design.md)，其中的长期目标仍可逐项追踪。

## 1. 实施范围与最新基线

本次以 `3e1488e` 为代码基线，保留自动页数讨论、用户确认、图片式独立大纲、逐页流水线，以及已移除页面分类规则的内容契约。
不重新引入 `narrative_role / evidence_kind`，不要求固定摘要页、决策页或卡片形式。`page_role / visual_type` 只用于实际渲染。

| 项目 | 实现 |
| --- | --- |
| 业务角色 | `coordinator`、`researcher`、`content`、`design`、`reviewer`，共 5 类 |
| Skill | 注册表共 12 类；新增 `slide-content / slide-design`，`deck-review` 升至 1.1.0 |
| 工具能力名称 | 注册表去重共 29 个，新增 `plan_sample_slide`；部分为程序调度的受控能力，并非全部开放给模型自由调用 |
| 执行协议 | 新生成工作流 `multi-v1`；旧任务仍为 `single-v1` |
| 基础设施 | Python、FastAPI、ARQ、现有 PostgreSQL、Redis 和 Storage，不增加服务或容器 |

默认 `MULTI_AGENT_ENABLED=true`。原生正文的传统 `/deck/generate`、逐页重试和直接 `slide-writing` 请求都进入同一执行器；图片工作台沿用 `/image-deck/generate`。
`POST /agent-runs` 可为支持的生成 Skill 显式指定 `execution_mode=single|multi`。其他 Skill 不接受显式 multi，避免把单次技能执行误报为多角色协作。

## 2. 角色、技能与权限

角色配置位于 `shared/agents/catalog.json` 和各角色的 `AGENT.md`。创建根任务时冻结五个角色的规范、Skill 及依赖内容、内容哈希和无密钥的模型配置。每个子任务拥有自己的 `ExecutionContext`、模型消息、检查点、执行记录及产物。

| 角色 | 交付 | 写入权限 |
| --- | --- | --- |
| 总控 | 目标、受众、术语及已确认页清单对应的协作计划 | 不改业务页面 |
| 资料 | 项目原文、稳定来源标识、冲突与缺口；修复时按配置补充网页搜索 | 不改业务页面 |
| 内容 | 原生内容块、论点引用、讲稿、缺口，或图片式上屏文案与讲稿 | 不输出几何布局 |
| 设计 | 原生布局候选、素材，或全稿视觉系统、单页视觉计划和图片候选 | 不提交最终页面 |
| 审核 | 只读审核报告、问题位置、负责人、依据与验收条件 | 不使用编辑或生图工具 |

有效工具权限取角色白名单与当前 Skill（含依赖）声明的交集。加载依赖不能扩大角色权限。确定性阶段也必须经过权限检查和工具预算预留；最终发布、租约和预算服务不作为模型工具开放。

结构化模型请求由公共客户端统一追加当前阶段 JSON Schema；本次移除了图片大纲生成器中的重复注入。新图片任务默认冻结 `image_pipeline_version=6`，结构大纲先保存，确认后执行内容准备；关闭 ReAct 时继续使用 v5。详见 [分片内容流水线](image-content-pipeline.md)。历史v4任务保留整稿文案门禁。原生及历史图片任务的模型计划摘要仍要求 `goal / audience_summary` 为字符串、`terminology` 为字符串数组；格式失败最多纠正一次，预算不足、取消与供应商故障不做格式重试。模型及推理强度保持原配置。

## 3. 原生生成链路

```mermaid
flowchart LR
    O[已确认大纲] --> C[总控计划]
    C --> R[按需资料核对]
    C --> W[逐页内容]
    R --> W
    W --> D[逐页布局]
    D --> A[候选配图]
    A --> Q[独立整稿审核]
    Q --> F[定向修复，最多两轮]
    F --> W
    F --> D
    Q --> G[版本、锁与清单检查]
    G --> P[一次事务发布目标页面]
```

- 内容契约 `PageContentDraft` 不含布局树。块 ID、来源引用和讲稿随草稿交接；悬空来源与重复块 ID 会被拒绝。
- 灵活布局的设计模型只返回布局树，必须完整覆盖内容块且不重复；固定布局复用已确认槽位和程序排版。
- 设计复用原生工作流中的流程图、来源绑定、排版、数据一致性、可读性和结构检查，不在该阶段再运行旧的内容生成与自动修复循环。
- 原生配图在候选区执行，复用现有图库、生图及资源存储；外部操作进入根预算和调用账本。
- 审核同时执行模型语义审核和现有整稿交付检查。硬错误阻止发布，建议保留为 warning。
- 事实、内容密度或引用问题交内容，布局问题交设计，证据缺口交资料后再交内容。每轮只重做受影响页。
- 补充网页证据作为版本产物交给内容、设计和审核，保留同一引用与原文，不在角色切换时丢失。
- 所有目标候选就绪并通过审核后，按项目、根任务、页面的顺序加短期行锁；检查大纲版本、来源签名、主题、布局模式、文字密度、页面 revision 和锁定块后统一写入。
- 生成前保留现有页面内容；后台候选不会逐页覆盖用户工作。人工修改或锁定会阻止旧结果发布。

若内容需要表格续页，返回计划调整问题，要求修改并重新确认大纲，不在设计期间静默扩大页清单。旅游页面继续使用领域渲染、事实检查与版本化来源讲稿。

## 4. 图片式生成链路

当前默认v5链路在大纲阶段建立共享事实与视觉基线，独立审核整稿规划，再按强依赖分片定稿和审核最终文案、讲稿、构图与证据。确认后精确复用通过的内容，程序组装提示词，各页独立生图与视觉审核。大纲修改或历史数据缺少准备结果时，通过的分片立即派发生图，其他分片继续审核。

硬错误只修复相关页，最多两轮；证据缺口才调用资料角色的受控检索工具。仍未通过的分片不发送生图请求，独立分片可继续。画面问题最多修正本页一次；最终节点程序汇总，通过后自动装配并回读PPTX。已生成图片、已审核内容和通过的交付文件均可复用。

完整流程、五类角色与Skill分工、哈希门禁、single兼容、迁移、恢复及限制见 [图片PPT生成前分片定稿与审核](image-content-pipeline.md)。旧v4任务和已有图片复核/编辑按各自冻结协议继续执行。Codex PPT保留用户确认代表样张，v5不再使用旧的合并规划快速样张。

## 5. 调度、依赖与恢复

PostgreSQL 是任务状态来源，ARQ 只传输任务 ID。根任务创建、领域状态和派发 outbox 在同一事务提交；发送失败由 reconciliation 补发。

子任务以 `(root_run_id, task_key)` 唯一，依赖边保存明确的上游产物 ID。未满足依赖的任务不入队；同页顺序执行，不同页可并行。原生根任务活动叶子上限取 `SLIDE_CONCURRENCY`；图片任务分别准入文本 `min(SLIDE_CONCURRENCY, SKILL_LLM_CONCURRENCY)` 和图片 `SKILL_IMAGE_CONCURRENCY`，默认各 3。Worker 为这两类容量之和另加 1 个调度余量，默认 7。就绪任务按阶段占用与页序公平派发，避免后页正文长期饥饿。全局模型和图片调用仍分别受原供应商上限限制。

根任务建立图后进入 `waiting_dependencies` 并退出 Worker，不持项目 advisory lock。子任务用 45 秒租约、10 秒心跳与递增 fencing token。租约过期可恢复，旧 Worker 无权写检查点、发布产物、结算或修改投影。

```text
pending → queued → running → completed
   └→ blocked（前序失败，未执行）
                    ├→ failed / budget_exhausted
                    ├→ waiting_user（付费结果不确定）
                    └→ pending（容量暂不可用）
根任务：queued → waiting_dependencies → completed / failed / cancelled
```

失败分支不妨碍独立页完成；未执行的后继递归标记为 `blocked`，明确停止原因。重试接续同一个根任务，恢复失败、中断节点和受阻后继，保留成功产物、累计用量与修复轮次。显式重试可采用已提高的配置额度；原期限已到时开启新的执行时段，所有活动子任务使用新期限，用量不会清零。失败后等待重试的时间不计入执行耗时，终止时间独立保存，不受后台更新影响。根任务结束会撤销活动子任务的写入权限。SSE 根事件保留子任务角色、阶段、页 ID、状态和产物引用；按数据库序号恢复，子任务结束不会关闭根流。

旧任务继续使用原执行器、项目 advisory lock、Skill 快照与领域恢复逻辑。关闭多 Agent 开关只影响新请求，活动 multi-v1 任务仍由该执行器处理。

## 6. 产物、来源与预算

产物外层保存 `schema_version / producer_run_id / producer_attempt / logical_key / artifact_version / input_hash / content_hash / artifact_refs`，业务内容位于 `payload`。发布后不原地修改，重试生成新版本。历史提案保留原有可应用 / 放弃协议。

项目来源在 `S1:1` 等快照引用之外，补充 `source_id / source_version / section_id / content_hash`；网页补充来源以内容哈希派生引用。旧位置编号仍可读取，不当作跨任务主键。

根预算按初始化后实际目标页数分配，限制模型、工具、Token 和图片调用。Token 默认 `min(6,000,000, 256,000 + 128,000 × 目标页数)`，基础额度覆盖全局规划与审核，单页样张为 384,000。通过 `AGENT_BUDGET_BASE_TOKENS / AGENT_BUDGET_TOKENS_PER_PAGE / AGENT_BUDGET_MAX_TOKENS` 配置。模型调用仍为 `min(1000, 20 + 18 × 页数)`，工具 `100 + 20 × 页数`，图片 `6 × 页数`。

外部调用前锁定根任务原子预留，供应商返回真实用量后结算；未知用量保留预留。错误说明触发的额度类型、已记录用量、本次 Token 预留及上限。子任务预算耗尽正确聚合为根任务 `budget_exhausted`。详情同时显示使用量、上限和待结算 Token 预留。价格不在此协议中，Token 额度不是供应商费用上限。

900 / 3600 秒分别沿用原生 / 图片式阶段时限；子任务恢复不重新获得完整时限，用户等待不计算主动阶段耗时。模型供应商、模型名、推理与超时等参数随根快照恢复，密钥从运行环境读取。

图片请求发送后丢失响应，或者进程在请求与落库之间退出时，进入 `external_outcome_unknown` 和 `waiting_user`。系统不会自动重发。用户在任务详情明确确认后才重发，原预留仍保留，并记录带输入哈希与 request_key 的决定。供应商不支持幂等或结果查询时，系统不承诺外部调用恰好一次。

多次不确定请求分别记录决定，全部处理后才恢复派发。暂停期间不消耗阶段期限；重复决定先释放事务锁，再触发调度，避免幂等重放与调度互相等待。阶段期限到达时仍保留待确认的外部操作。

## 7. API 与前端

全部接口继续验证项目所有权，子任务、产物与事件不跨项目开放。

| 接口 | 行为 |
| --- | --- |
| `POST /agent-runs` | 支持生成任务的 execution_mode，保留 Skill 和 request_key |
| `GET /agent-runs` | 最近 100 个根 / 独立任务，隐藏内部子节点 |
| `GET /agent-runs/{id}` | 角色、阶段、执行协议、聚合进度、修复轮次、预算与结果 |
| `GET /agent-runs/{id}/children` | offset / limit 查询子任务，单次最多 500 |
| `GET /agent-runs/{id}/artifacts` | offset / limit 查询根及子任务产物，单次最多 500 |
| `GET /agent-runs/{id}/events` | 根事件流，兼容 after_seq / Last-Event-ID |
| `POST /agent-runs/{id}/cancel` | 根取消与级联 |
| `POST /agent-runs/{id}/retry` | multi 补做失败阶段；single 保留新建任务语义 |
| `POST /agent-runs/{id}/decisions` | 确认重发指定不确定请求，校验 expected_hash |

现有大纲与样张确认 API、提案 apply / dismiss 和导出接口保留。已确认清单在生成根任务中冻结；确认和生成仍按现有用户动作衔接，不重复创建另一条全自动生成入口。

任务中心与图片工作台增加可展开的角色进度、子任务状态、证据缺口、审核和修复记录。详情自动读取全部分页。等待不确定请求时显示具体原因和确认重发操作。仍采用原有右侧预览、讲稿、版本选择与导出菜单。

图片工作台使用独立的一秒时钟刷新耗时，顶部、预览与对话共用同一时间值，不依赖轮询数据发生变化。任务结束后详情重新读取最终子任务状态；历史失败任务遗留的 `pending` 后继也显示为未执行。

## 8. 代码位置

| 位置 | 作用 |
| --- | --- |
| `shared/agents/`、`registry.py` | 可信角色与 Skill 快照、工具权限 |
| `contracts.py`、`artifacts.py` | 交接契约、不可变产物与依赖绑定 |
| `planning_cache.py` | 同项目、同版本的证据与规划缓存及复用出处 |
| `orchestrator.py` | DAG、并发准入、定向修复与最终发布 |
| `multi_tasks.py` | 独立上下文、角色执行、事件与恢复 |
| `leases.py / budgets.py / outbox.py / decisions.py` | 租约、预算账本、可靠派发与确认 |
| `native.py / assets.py / image_workflow.py` | 原生内容 / 布局 / 素材和图片式阶段适配 |
| `AgentRunDetails.tsx` | 工作台角色进度与审核详情 |

上述 Python 文件均位于 `backend/app/modules/agents/`，前端文件位于 `frontend/src/features/agents/`。领域算法仍位于既有 engine，未搬进提示词。

## 9. 迁移、启停与回退

新增迁移 `e1f2a3b4c5d6` 的父节点为真实 head `d0e1f2a3b4c5`（方案讨论存储），不是旧预览中的自动页数迁移。迁移扩展 agent_runs，并新增依赖、outbox、调用账本和决定表，历史记录默认 single-v1。

业务库升级前备份，只做增量 upgrade。复用项目 PostgreSQL `127.0.0.1:39432`、共享 Redis `127.0.0.1:16379/15` 和 `aippt:` 前缀，不更改共享服务。

```bash
backend/.venv/bin/python scripts/local_backend.py migrate
backend/.venv/bin/python scripts/dev.py restart
```

启动器先检查项目队列空闲；端口仍为 API 39800、Web 39173。回退新任务默认路由时设置 `MULTI_AGENT_ENABLED=false`，等待活动任务结束或明确取消，再升级兼容进程。活动 multi 任务仍受准入保护，旧生成入口不能并发覆盖同一项目。保留新表、产物和备份，不做破坏性 downgrade。

## 10. 验证与后续扩展

测试统一通过 `backend/.venv/bin/python scripts/test_local.py ...`，自动创建、清理独立数据库与 Redis 前缀。专项测试位于 `test_multi_agents.py`，覆盖角色交接、修复、版本冲突、预算竞争、租约恢复、取消、选择性重试、付费不确定决定、用户隔离，以及真实三槽 ARQ Worker 同时完成两个根任务。现有单 Agent、图片式、页数与导出测试继续作为兼容门禁。

自动化测试使用脚本模型与图片供应商，验证真实数据库 / 队列中的执行协议，不代替真实模型的内容质量评测。实际运行与验证结果见 [multi-agent-validation.md](multi-agent-validation.md)。

尚未引入 RAG、向量检索、独立 OCR、动态 Agent 自主组队或供应商计费查询。当前跨输入变化的复用策略以安全拒绝旧候选为主；自动重建受影响依赖的后续图、统一跨大纲确认的长生命周期根任务及更细的成本优化，仍可在此执行底座上扩展，不属于已验收能力。
