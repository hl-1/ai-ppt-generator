# 配置位置、用途与读取顺序

| 文件/目录 | 用途 | Git |
| --- | --- | --- |
| `.env` | 本地开发 Compose 变量 | 忽略 |
| `.env.example` | 本地 Compose 变量模板 | 提交 |
| `backend/.env` | Python 开发 API/Worker 配置 | 忽略 |
| `backend/.env.ai.ppt.generator.local` | 本机专用配置，存在时优先于 `backend/.env` | 忽略 |
| `backend/.env.example` | 后端配置字段和示例 | 提交 |
| `../dev-infra/projects/aippt.env` | 共享环境的本项目连接配置，启动器读取 | 仓库之外 |
| `deploy/.env.production` | 生产 Compose 和 API/Worker 配置 | 忽略 |
| `deploy/.env.production.example` | 生产配置模板 | 提交 |
| `deploy/certs/` | 当前 Nginx 的 TLS 证书及私钥 | 忽略 |
| `shared/` | 版本化技能、主题、布局和跨端设计规则 | 提交 |
| `.local/` | 本机运行数据、日志、报告和缓存 | 忽略 |

## Python

`Settings` 首先采用显式传入的字段，其次是进程环境变量，再读取环境文件，最后使用
代码默认值。进程环境变量 `APP_ENV=production` 选择 `deploy/.env.production`，
其他值优先选择 `backend/.env.ai.ppt.generator.local`，不存在时选择 `backend/.env`。
环境文件路径相对于仓库根，不受当前工作目录影响。
`Settings` 在进程内缓存，修改后需要重启 API 和 Worker。

生产 Compose 通过 `env_file` 注入 `deploy/.env.production`，并明确覆盖
`APP_ENV`、`DATABASE_URL`、`REDIS_URL`，使数据库和队列走容器内服务名。
根 `.env` 不作为 Python 开发设置的自动回退文件。

本地使用 `scripts/local_backend.py` 启动 API、Worker 和迁移。它优先保留显式进程环境，
再读取 `../dev-infra/projects/aippt.env` 的连接配置；共享 Redis 凭据也兼容现有共享私有 `.env`。
共享目录可用 `AIPPT_DEV_INFRA` 指定。默认 Redis 为 16379/15，前缀 `aippt:`；
数据库保留项目 PostgreSQL 39432 配置。启动器不输出凭据，不创建或重启中间件。

## 配置组

- 数据库/队列：`DATABASE_URL`、`REDIS_URL`、`REDIS_PREFIX`；API 与 Worker 必须一致。
- 任务执行：`AGENT_RUNS_ENABLED=true`、`MULTI_AGENT_ENABLED=true`、`AGENT_REACT_ENABLED=true`、`AGENT_REACT_MAX_ROUNDS=12`、`AGENT_TIMEOUT_SECONDS=900`。ReAct 开关只选择新任务执行器，历史任务继续按冻结版本恢复；每个角色每次执行最多 12 轮模型决策，根预算与原期限继续生效。详见 [ReAct 实施说明](react-multi-agent.md)。
- 自动图片整稿使用 `SKILL_DELIVERY_TEXT_CONCURRENCY=10`、`SKILL_DELIVERY_IMAGE_CONCURRENCY=10` 和 `SKILL_DELIVERY_IMAGE_ESTIMATE_SECONDS=70` 做容量估算。单图估时以实际供应商延迟校准。详见 [固定图片工作流](fixed-image-delivery.md)。
- 前端任务面板：`VITE_AGENT_RUNS_ENABLED` 默认开启；`false` 使用旧同步编辑入口。
- 认证/跨域：`JWT_SECRET`、`JWT_ALGORITHM`、`JWT_EXPIRE_MINUTES`、`CORS_ORIGINS`。
- 标准模式文本模型：`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_TIMEOUT_SECONDS`。
- Skill 文本规划：Baoyu 和 Codex PPT 共用 `SKILL_LLM_API_KEY`、`SKILL_LLM_BASE_URL`、`SKILL_LLM_MODEL`、`SKILL_LLM_REASONING_EFFORT`、`SKILL_LLM_TIMEOUT_SECONDS`。默认 `gpt-6.1-sol`，Responses 协议、`xhigh` 推理；大纲、整套设计、逐页提示词、讲稿及图片审稿均走此组，不回退到 `LLM_*`。
- 统一大模型：在本机环境文件设置 `UNIFIED_LLM_ENABLED=true`，新任务的原生模式、Skill、审稿、旅行研究及配图规划共用 Responses 模型，默认 `UNIFIED_LLM_MODEL=gpt-6.2-sol` 和 `UNIFIED_LLM_REASONING_EFFORT=low`。推理档位也适用于自动整稿和方案讨论。默认 `UNIFIED_LLM_BASE_URL=https://codex.wlbclub.com`、`UNIFIED_LLM_TIMEOUT_SECONDS=300`。本地使用该 HTTPS 服务时可从 Codex 的本机授权读取凭据，也可显式配置 `UNIFIED_LLM_API_KEY`。设为 `false` 并重启 API 和 Worker 即可切回 `LLM_*` 和 `SKILL_LLM_*`。有已保存模型配置的任务继续使用其原配置。
- 模型菜单由本地的 `UNIFIED_LLM_SELECTION_OWNER` 和 JSON 列表 `UNIFIED_LLM_SELECTABLE_MODELS` 启用。本地菜单提供「6.2 Sol 轻度」和「DeepSeek」，后者启用原有的两组模型配置。选择适用于后续任务，保存在 `.local/runtime/model-selection`。
- 原生配图：`IMAGE_PROVIDER`、`IMAGE_API_KEY`、`IMAGE_BASE_URL`、`IMAGE_MODEL`、`UNSPLASH_ACCESS_KEY`。
- Skill 整页生图：Baoyu 和 Codex PPT 共用 `SKILL_IMAGE_API_KEY`、`SKILL_IMAGE_BASE_URL`、`SKILL_IMAGE_MODEL`、`SKILL_IMAGE_SIZE`、`SKILL_IMAGE_QUALITY`；独立于原生配图和文本配置。详细流程与本地凭证读取见 [图片式 Skill](image-deck-skills.md)。
- 旅行：`AMAP_API_KEY`、`QWEATHER_API_HOST`、`QWEATHER_API_KEY`、`FIRECRAWL_API_KEY`，以及 `TRAVEL_*` 超时和并发配置。
- 视频：`TRAVEL_VIDEO_COOKIE_FILE`、`TRAVEL_VIDEO_ASR_ENABLED`、`TRAVEL_VIDEO_ASR_MODEL` 等。
- 媒体：`STORAGE_DRIVER=local|cos`、`STORAGE_LOCAL_DIR`、`COS_*`。
- PPTX 预览：`PREVIEW_SOFFICE`、`PREVIEW_PDFTOPPM`、`EXPORT_REQUIRE_PREVIEW`。
- Compose 数据库密码：`POSTGRES_PASSWORD`；生产环境必须填写。

后端默认本地媒体目录为 `.local/runtime/storage/`。生产 Compose 将同一
`storage_data` 卷挂载给 API 和 Worker。使用 COS 时通过 `STORAGE_DRIVER=cos` 选择驱动。
自定义 `STORAGE_LOCAL_DIR` 应使用绝对路径，并确保 API 和 Worker 指向相同位置。

Python 的统一路径定义在 `backend/app/core/paths.py`：字体位于 `backend/fonts/`，
流程图入口为 `tools/diagram-engine/engine.mjs`，测试报告位于 `.local/reports/`。

硅基流动文本和生图分别使用 `LLM_*` 与 `IMAGE_*` 配置，可填写不同的 API Key。
两组 `BASE_URL` 均使用 `https://api.siliconflow.cn/v1`，生图设置 `IMAGE_PROVIDER=openai`。
文本思考开关会映射为硅基流动的 `enable_thinking`，生图适配其 `image_size` 参数和
`images` 响应格式；`Qwen/Qwen-Image` 使用官方推荐尺寸。

任务层回退需同时关闭后端和前端开关，并先完成或取消活动任务。
生产保留既有 Redis 命名空间（原来无前缀时设置 `REDIS_PREFIX=`），不要直接切换队列前缀。
完整迁移、预算和回退说明见 [skill-agent-refactor.md](skill-agent-refactor.md)。
