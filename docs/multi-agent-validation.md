# 2026-11-25 ReAct 改造验证边界

本次按用户要求不运行测试，不调用模型或生图、不启动或重启服务。仅进行静态代码检查、API 类型同步和差异审阅；历史测试记录不代表新执行器已通过运行验证。需由用户验证动态委派、Skill 加载、来源检索、独立审核、局部修复、取消恢复与未知生图结果处理。实施细节见 [ReAct 多智能体](react-multi-agent.md)。

静态检查：Python Ruff、TypeScript `tsc -b --pretty false` 和 `git diff --check` 通过；OpenAPI 已重新导出并同步前端类型。未进行功能测试或性能测量。

# 多智能体改造验证记录

2026-11-24 最新修复：图片流程 v4 将独立来源校验前置到全部目标生图之前，最多两轮修正文案，未通过时生图调用为 0；视觉问题仍只局部重画一次，资料提示不触发重画。内部来源编号从文案、讲稿与生图提示词过滤，来源记录保留。默认文本 3 槽与图片 3 槽并行、Worker 7 槽，真实 ARQ 用例验证请求重叠且未超过供应商配置。待确认时停止旋转与生成计时并更新已完成角色计数。

最新相关三套测试 **69 passed**；补充讲稿过滤与边界处理后，相关筛选回归 **11 passed**。复用既有 PostgreSQL / Redis 的独立测试资源并已清理；前端 build / lint、Ruff 和空白检查通过，保留既有警告。另直接核对引用紧邻中文/冒号时仍被过滤，以及暂停后的进度汇总。应用已于原端口 API 39800 / Web 39173 重启；内置浏览器确认原项目显示“任务已暂停”，生成耗时冻结为 30 分 48 秒（不含等待确认），协作记录默认展开。旧 v2 任务和图片保留，未知付费请求没有自动重发。

本轮未重新生成付费整稿，实际新流程耗时尚未测量；行为测试不能作为固定提速比例的证据。具体旧任务时间线和无效重画分析见 [性能记录](image-generation-performance.md)。

2026-11-24 补充：已有样张直接生成剩余页，覆盖正常版本一次确认、失败/取消后复用图片、旧资料缺口复核及实际错误拦截。样张不重复生成，剩余页面在样张审核通过后才派发。后端相关三套测试共 63 项通过，前端 build / lint 通过（保留既有警告）。

同日原端口重启后，使用现有账号的项目核验：沿用已保存样张创建了目标为其余 12 页的任务；界面“检查已有样张”显示已完成，历史缺口复核记录可见，随后进入视觉规划与资料阶段。该观察确认续生成链路已真实启动，不代表其余 12 页已经全部完成。复用既有项目 PostgreSQL 和共享 Redis，未修改共享服务；测试临时资源已清理。

2026-11-23 后续性能与预算调整：新增 5 项行为测试后，`test_multi_agents.py / test_image_decks.py / test_agents.py` 合计 60 项通过。覆盖目标页设计、规划缓存失效、一次规划样张、样张审核门禁和预算重试不重复生图；真实 xhigh 文本规划冷启动测得 144.77 秒。具体口径与限制见 [性能及预算记录](image-generation-performance.md)。

日期：2026-11-23。代码基线：`3e1488e`。实现说明见 [多智能体架构](multi-agent-architecture-preview.md)，实施前原方案保留在 [设计存档](archive/multi-agent-architecture-design.md)。

实现提交：后端与隔离测试 `93ebd50`，前端与 API 类型 `d303f48`。

## 1. 本次交付与验收边界

已确认大纲后的原生正文、Baoyu 与 Codex 图片生成默认使用 `multi-v1`。五类角色拥有独立上下文，通过不可变产物与明确依赖交接；实现根共享预算、调用账本、租约隔离、outbox、有限审核修复、选择性重试和付费请求结果不确定时的用户决定。原生页面在全部目标审核通过后统一发布，图片式保留现有逐页流水线、样张门禁和版本记录。

大纲讨论与确认、独立编辑、流程图和旅行查询保留既有入口。统一跨大纲确认的长期根任务、URL 导入的独立持久化节点、输入变化后的自动重建与无关页复用，以及真实质量和成本对照评测，尚未完成验收。当前采用版本冲突拒绝旧候选，避免覆盖新输入；不能把本次交付理解为原设计中所有后续目标均已完成。

## 2. 自动化检查

全部后端测试经 `scripts/test_local.py` 运行，使用已有 PostgreSQL 的随机测试库和共享 Redis 的随机命名空间。未连接业务库执行破坏性测试，未创建额外中间件实例。

| 检查 | 结果 | 本地报告 |
| --- | --- | --- |
| 多智能体、原任务层、图片式、模型配置专项 | **55 passed**，2 个 ARQ 依赖弃用提示，16.56 秒 | `.local/reports/multi-agent-final-targeted.log` |
| 全量后端回归 | **1114 passed / 11 failed / 4 skipped**，71.33 秒，包含恢复与幂等重放边界用例 | `.local/reports/multi-agent-full-final.log` |
| 既有失败基线复现 | 11 项失败名称与本轮全量一致 | `.local/reports/rule-removal-baseline-tests.log` |
| 后端 Ruff | 通过 | 检查 app、新增迁移、改动测试和测试启动器 |
| OpenAPI 与 TypeScript 类型 | 已重新导出并更新 `frontend/src/api/schema.d.ts` | `.local/reports/openapi.json` |
| 前端生产构建 | 通过；已有大 bundle 提示 | `.local/reports/multi-agent-web-build.log` |
| 前端 Lint | 通过；6 项既有组件 / Hook 提示 | `.local/reports/multi-agent-web-lint.log` |
| Git 空白检查 | `git diff --check` 通过 | — |

专项覆盖：

- 独立角色、内容与设计分离、灵活布局保留块身份、审核权限不能随 Skill 依赖扩大。
- 实际执行一次独立审核与定向修复；网页补充证据交给内容、设计和审核后引用仍可追溯。
- 产物哈希、明确依赖、幂等重放、跨用户访问拒绝与人工编辑 revision 冲突保护。
- 并发领取、根预算争抢、租约过期与 fencing、根取消级联、失败阶段补做保留成功产物及预算。
- 图片一次局部重生成、付费结果不确定时停止自动重发、输入哈希决定与幂等重放。
- 多个不确定请求分别确认，全部处理后恢复；暂停不消耗阶段期限；独立分支容量退避不会被其他分支失败提前终止。
- 关闭默认开关后，旧入口仍不能绕过活动 multi 根任务；无待生成页面时不调用模型。
- **共享 Redis 的隔离命名空间中，真实三槽 ARQ Worker 同时完成两个根任务**，根等待不占槽，无父子等待死锁。

## 3. 全量回归的既有失败

以下 11 项在改造前基线中同样复现，本次未将其标记为通过：

```text
test_decks_api.py::test_worker_flex_generation_persists_layout_tree
test_image_features.py::test_deck_queues_images_only_after_body_ready
test_regression.py::test_corpus_covers_all_layouts_and_block_types
test_regression.py::test_theme_switch_keeps_content_fingerprint
test_regression.py::test_regression_editability_and_overflow_gate
test_topic_generation.py::test_regeneration_replaces_legacy_topic_before_enqueue
test_topic_generation.py::test_outline_worker_loads_full_topic_independent_of_title
test_travel_video.py::test_search_to_advice_to_ppt_chain[10-flex]
test_travel_video.py::test_search_to_advice_to_ppt_chain[10-fixed]
test_travel_video.py::test_douyin_dom_reads_numeric_controls_and_ai_chapters_even_with_hidden_player
test_travel_video.py::test_douyin_player_duration_and_structured_data_without_time_text
```

涉及旧测试生成结果与当前校验契约不符、回归语料未覆盖现有块类型、旅行页数预期，以及两项缺少 Playwright Chromium 的页面解析测试。按本地浏览器规则，本轮未安装或启动外部浏览器。其余跳过项保留测试自己的条件，真实模型测试默认需显式启用。

## 4. 真实供应商冒烟：未通过，受额度阻塞

在隔离测试环境两次尝试当前标准文本模型 `deepseek-ai/DeepSeek-V4.1-Flash`，供应商返回 **HTTP 402 / code 30001**，错误归类为 `credits_exhausted`，即模型额度不足。没有擅自更换模型、凭据或反复重试。

本地报告：`.local/reports/multi-agent-live.log`、`.local/reports/multi-agent-live.json`。代码已将该原因映射为可读错误。此前 single-v1 的真实生成与导出记录不作为本次 multi-v1 的真实模型验收。

脚本供应商已证明任务执行协议和恢复行为；**真实内容质量、实际图片质量、完整真实供应商生成及 PPTX 交付仍待额度恢复后验证**，不能据此承诺多智能体一定更快、更省或内容更好。

额度恢复后，可显式运行以下测试。它使用真实文本供应商，可能产生费用，仍由启动器创建、清理隔离资源：

```bash
AIPPT_LIVE_AGENT_SMOKE=1 backend/.venv/bin/python scripts/test_local.py -q tests/test_multi_agents_live.py
```

## 5. 本地迁移与重启

业务库迁移前已确认项目队列空闲并生成 `pg_dump -Fc` 备份，使用现有容器内的 `pg_restore --list` 检查归档目录可读；未将目录可读检查等同于完整恢复演练。

- 备份：`.local/backups/multi-agent-20261123-191006/aippt-before-migration.dump`，607533 字节；同目录保留 metadata 和恢复目录清单。
- SHA256：`7928ede79eca33b37e37726ed73555f58dc207e5a3e9b8c60bbde6f629339310`。
- 业务库已从 `d0e1f2a3b4c5` 增量升级到 **`e1f2a3b4c5d6`**；隔离测试库也已验证完整迁移链。
- 历史 15 条任务保持 `single / single-v1`，未批量改写成新执行器。
- 已使用项目启动器重启 API、Worker、Web，API **39800**、Web **39173**，两个任务开关均启用。
- `/api/v1/health` 返回 database=ok、redis=ok；新增 children / artifacts / decisions 已出现在运行中的 OpenAPI，Worker 心跳存在。
- 内置浏览器使用现有登录会话，打开已有 5 页演示稿、预览及历史任务中心成功；未通过浏览器创建账号、触发生图或覆盖现有演示稿。该检查不代替新任务的真实生成验收。

基础设施复用：项目专用 PostgreSQL `127.0.0.1:39432` 和共享 Redis `127.0.0.1:16379/15`、`aippt:` 前缀。保留项目 API / Worker / Web 和既有专用 PostgreSQL；未创建、重启或停止共享 MySQL、Redis、Elasticsearch、MinIO，也未修改 scanner。测试临时库和 Redis 命名空间均已清理；备份、日志与验证报告保留在 Git 忽略的 `.local/`。

## 6. 界面测试步骤

1. 在 `http://localhost:39173` 打开项目，沿用材料 → 大纲 → 确认 → 生成入口。固定 / 自动页数、标准 / Baoyu / Codex 选择方式保持现有交互。
2. 大纲确认后开始生成，在“项目任务与历史”或图片工作台展开“查看协作进度与审核记录”，观察总控、资料、内容、设计、审核计数和子阶段；资料角色按输入需要出现。
3. 模拟供应商失败后选择任务“重试”，确认补做失败阶段、保留成功产物和已消费用量。若原阶段期限到达，按最新输入创建新生成任务。
4. 图片请求结果不确定时，在详情逐项决定是否“确认重发这次请求”。重发可能再次计费，必须由用户明确确认；也可取消任务。
5. 原生任务生成期间手动修改页面，确认旧候选因 revision 冲突停止发布；通过审核的整份目标页面才统一更新。图片未通过局部审核的版本不可选用，整稿审核失败仍阻止导出。

当前标准模型额度不足时，第 2 步可能停在“模型额度不足”，应先处理供应商额度再进行质量验收。

## 7. 回退

关闭新任务默认协作路由：设置 `MULTI_AGENT_ENABLED=false` 并按空闲检查重启项目进程。已有 multi 任务按自身 `executor_version` 恢复，不能中途由旧 Worker 接管；活动任务先等待结束或明确取消。

保留新增表、产物与备份，不执行降级清库或删除卷。整个任务层回退另见 [Skill 与任务执行架构](skill-agent-refactor.md)。

## 8. 已有图片继续处理（2026-11-24）

`scripts/test_local.py -q tests/test_multi_agents.py tests/test_image_decks.py tests/test_agents.py`：**83 passed**（99.58 秒）。覆盖取消后的具体图片版本恢复、旧流程资料提示、仅补整稿审核、缺一页只生成一页、视觉和事实问题定向修复、未解决事实问题零生图、显式重新生成、更换样张失效及结果不确定请求拦截。恢复保留已有 URL、版本编号和用户讲稿，成功后导出，失败仍阻止导出。

前端构建、lint 和相关后端 Ruff 检查通过。内置浏览器复用已有登录会话验证当前项目：显示“已保存 13 / 13 页”，已知旧图含内部来源编号时显示“修复样张”及修复说明。正常旧图是否可沿用由服务端按原产物与当前输入、样张版本计算。截图：`.local/screenshots/image-deck-recovery.png`。

复用项目现有 PostgreSQL :39432 与共享 Redis :16379/15；独立测试库及 Redis 测试前缀均已清理，未创建额外中间件。空闲检查后仅重启本项目 API、Worker 和 Web；未触发真实付费生图或覆盖业务演示文稿。
