# Baoyu 与 Codex PPT 集成

创建页可选择标准可编辑、Baoyu 幻灯片、Codex 图片 PPT。前者使用原生内容块；
后两者按第三方风格生成完整页面图片，可预览、修改生成要求、切换图片版本、编辑讲稿，
并导出 PPTX / PDF。图片内文字不能直接逐字编辑，PPTX 每页包含一张完整图片及演讲备注。

## 使用

1. 在创建页选择生成方式和对应风格。标准可编辑支持主题、文字、文档；两个图片 Skill 展示文字和文档输入，使用已提供的材料。
2. 编辑并确认大纲。Baoyu 支持最多 30 页；Codex PPT 沿用项目限制。
3. Baoyu 可直接生成全部页面；Codex PPT 先生成代表内容页样张，确认当前版本后生成其余页。
4. 检查图片文字和画面，用修改要求逐页重新生成。切换样张或重新生成样张后，需要重新确认并生成其余页。
5. 页面全部成功后导出。失败与取消保留已成功图片，重试只补未完成页；整份重新生成是单独操作。

## 配置

| 配置组 | 用途 | 使用者 |
| --- | --- | --- |
| `LLM_*` | 大纲、逐页视觉提示词、讲稿 | 三种生成方式 |
| `IMAGE_*` | 原生页面中的配图 | 标准可编辑 |
| `SKILL_IMAGE_*` | 完整页面图片 | Baoyu 与 Codex PPT 共用 |

```dotenv
SKILL_IMAGE_API_KEY=
SKILL_IMAGE_BASE_URL=https://codex.wlbclub.com/v1
SKILL_IMAGE_MODEL=gpt-image-2.5-flare
SKILL_IMAGE_SIZE=2560x1440
SKILL_IMAGE_QUALITY=medium
SKILL_IMAGE_TIMEOUT_SECONDS=180
SKILL_IMAGE_CONCURRENCY=3
SKILL_IMAGE_REFERENCES_ENABLED=false
```

本地开发、默认供应商且未显式填写 Key 时，从 `~/.codex/auth.json` 的 `OPENAI_API_KEY`
读取，不写入项目文件。自定义供应商和生产环境均需显式注入 `SKILL_IMAGE_API_KEY`。
不会回退使用 `IMAGE_API_KEY` 或 `LLM_API_KEY`。API 与 Worker 需要相同配置和可访问的凭证。
更改配置后重启本项目 API / Worker。

生成请求使用 OpenAI 兼容 `/images/generations`，包含 model、prompt、n=1、size、quality、
output_format=png，读取 `data[].b64_json`。供应商需要支持至少 1280×720 的 16:9 输出。
应用按实际图片验收，不裁剪页面文字，不用图库补缺。超时或尺寸不合格均可重试。

`SKILL_IMAGE_REFERENCES_ENABLED` 默认关闭。关闭时，两种 Skill 通过相同风格资料约束画面；
开启后 Codex PPT 还会向 `/images/edits` 发送已确认样张作为参考，需要先验证供应商兼容性。
当前版本未接入上传图片原样复用和自动 OCR / 视觉审稿，样张确认也不保证每页文字均准确。
长任务可调整既有 `AGENT_TIMEOUT_SECONDS`，达到预算上限时成功图片保留。

## 资源、数据和任务

上游固定在 `shared/third-party-skills/manifest.json` 的提交。原始目录保留供审阅，
应用入口注册在 `shared/skills/catalog.json`，适配详情见
[ADAPTER.md](../shared/third-party-skills/ADAPTER.md)。升级方法也在该文件中。

新增迁移 `b8c9d0e1f2a3` 为项目添加 generation_method、skill_style、image_deck，
旧项目默认 native。图片任务复用既有 AgentRun、队列恢复、取消、预算和项目锁。
image_deck 保存资源快照、模型参数、逐页结果、审批、版本与乐观锁 revision，不保存凭证。
提示词和图片放入既有项目 Storage。原生 PPTX 验收保持原路径，图片式导出有独立检查。

验证命令（复用既有 PostgreSQL 和共享 Redis，自动清理临时测试库与前缀）：

```bash
backend/.venv/bin/python scripts/test_local.py tests/test_image_decks.py -q
```
