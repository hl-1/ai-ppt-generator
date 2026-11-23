# Baoyu 与 Codex PPT 集成

创建页可选择标准可编辑、Baoyu 幻灯片、Codex 图片 PPT。前者使用原生内容块；
后两者按第三方风格生成完整页面图片，可预览、修改生成要求、切换图片版本、编辑讲稿，
并导出 PPTX / PDF。图片内文字不能直接逐字编辑，PPTX 每页包含一张完整图片及演讲备注。

## 使用

1. 在创建页选择生成方式和对应风格。标准可编辑支持主题、文字、文档；两个图片 Skill 展示文字和文档输入，使用已提供的材料。
2. 编辑大纲。Baoyu 点击“生成 PPT”后确认大纲并直接启动全部页面生成，最多支持 30 页。
3. Codex PPT 点击“生成代表样张”后确认大纲并生成代表内容页，确认当前样张版本后生成其余页。
4. 检查图片文字和画面，用修改要求逐页重新生成。切换样张或重新生成样张后，需要重新确认并生成其余页。
5. 页面全部成功后导出。失败与取消保留已成功图片，重试只补未完成页；整份重新生成是单独操作。

## 配置

| 配置组 | 用途 | 使用者 |
| --- | --- | --- |
| `LLM_*` | 标准模式文本规划 | 标准可编辑 |
| `IMAGE_*` | 原生页面中的配图 | 标准可编辑 |
| `SKILL_LLM_*` | 大纲、整套设计、逐页提示词、讲稿、图片审稿 | Baoyu 与 Codex PPT 共用 |
| `SKILL_IMAGE_*` | 完整页面图片 | Baoyu 与 Codex PPT 共用 |

两个 Skill 的文本步骤独立使用 `gpt-6.1-sol`，走 Responses 协议及 `xhigh` 推理，
不修改或回退到默认 `LLM_*`。首次规划全套统一视觉系统与各页构图；确认样张后，
只根据样张实际画面校准视觉系统，复用已有内容与构图，后续任务复用已保存的校准结果。
上屏文案与讲稿分开，封面最多 120 个非空白字符，内容页最多 360 个；超限或结构错误
自动修复一次。设计资料包含对应 Skill 的内容、布局、风格与讲稿规则。
逐页异步执行规划、生图与检查：每页提示词校验并保存后即可调用 `SKILL_IMAGE_*`，
其他页同时继续规划，不再等待整份提示词完成。文本规划和图片检查共用文本并发上限，
生图使用独立并发上限。单页规划失败只影响该页，其他页继续执行。
图片返回后立即保存并显示预览，检查通过后才标为就绪并允许确认或导出。
界面显示实际处理阶段、已用时间及当前页面的编排、生图或检查状态。
生成后将实际图片交给独立 GPT 检查文字、截断、重叠和明显风格问题，失败自动重试一次，
候选版本和审稿结果均保留。重复失败的页面标记为失败，整份不允许导出。
已确认样张参与后续整套视觉系统提取与逐页审稿，避免只根据风格名称推测样张效果。

```dotenv
SKILL_LLM_API_KEY=
SKILL_LLM_BASE_URL=https://codex.wlbclub.com
SKILL_LLM_MODEL=gpt-6.1-sol
SKILL_LLM_REASONING_EFFORT=xhigh
SKILL_LLM_TIMEOUT_SECONDS=300
SKILL_LLM_STREAMING=true
SKILL_LLM_CONCURRENCY=3
SKILL_DECK_TIMEOUT_SECONDS=3600
SKILL_IMAGE_API_KEY=
SKILL_IMAGE_BASE_URL=https://codex.wlbclub.com/v1
SKILL_IMAGE_MODEL=gpt-image-2.5-flare
SKILL_IMAGE_SIZE=2560x1440
SKILL_IMAGE_QUALITY=medium
SKILL_IMAGE_TIMEOUT_SECONDS=180
SKILL_IMAGE_CONCURRENCY=3
SKILL_IMAGE_REFERENCES_ENABLED=true
```

本地开发、默认供应商且未显式填写 Key 时，两组配置各自从 `~/.codex/auth.json` 的
`OPENAI_API_KEY` 读取，不写入项目文件。项目不修改 Codex 的 `config.toml`；模型、接口及
推理强度在自己的 `SKILL_*` 配置中固定。自定义供应商和生产环境均需显式注入
`SKILL_LLM_API_KEY`、`SKILL_IMAGE_API_KEY`；二者可以不同。
不会回退使用 `IMAGE_API_KEY` 或 `LLM_API_KEY`。API 与 Worker 需要相同配置和可访问的凭证。
更改配置后重启本项目 API / Worker。

生成请求使用 OpenAI 兼容 `/images/generations`，包含 model、prompt、n=1、size、quality、
output_format=png，读取 `data[].b64_json`。供应商需要支持至少 1280×720 的 16:9 输出。
应用按实际图片验收，不裁剪页面文字，不用图库补缺。超时或尺寸不合格均可重试。

`SKILL_IMAGE_REFERENCES_ENABLED` 默认开启，已验证默认供应商与 `gpt-image-2.5-flare`。
Codex PPT 向 `/images/edits` 发送已确认样张作为参考；首次样张与 Baoyu 页面使用
`/images/generations`。自定义供应商不支持参考图时可关闭，仍保留基于样张的视觉系统提取与审稿。
既有任务使用自己的参数快照；开启参考图后，重新生成并确认样张，再生成其余页。
当前版本未接入上传图片原样复用或独立 OCR；GPT 图片审稿也不能保证每个字符均准确。
同模型与设计流程用于缩小效果差距，不保证与 Codex 逐像素相同。
图片 Skill 的整份任务时限由 `SKILL_DECK_TIMEOUT_SECONDS` 控制，默认 3600 秒；
标准模式继续使用 `AGENT_TIMEOUT_SECONDS`。达到预算上限时成功图片保留。

## 资源、数据和任务

上游固定在 `shared/third-party-skills/manifest.json` 的提交。原始目录保留供审阅，
应用入口注册在 `shared/skills/catalog.json`，适配详情见
[ADAPTER.md](../shared/third-party-skills/ADAPTER.md)。升级方法也在该文件中。

新增迁移 `b8c9d0e1f2a3` 为项目添加 generation_method、skill_style、image_deck，
旧项目默认 native。新图片任务默认采用 multi-v1 的角色任务、租约、根预算和 outbox；历史任务保留原执行协议。
新增执行层迁移为 `e1f2a3b4c5d6`。角色拆分、逐页流水线与不确定付费请求处理见 [多智能体架构](multi-agent-architecture-preview.md)。
image_deck 保存资源快照、模型参数、逐页结果、审批、版本与乐观锁 revision，不保存凭证。
提示词和图片放入既有项目 Storage。原生 PPTX 验收保持原路径，图片式导出有独立检查。

验证命令（复用既有 PostgreSQL 和共享 Redis，自动清理临时测试库与前缀）：

```bash
backend/.venv/bin/python scripts/test_local.py tests/test_image_decks.py -q
```
