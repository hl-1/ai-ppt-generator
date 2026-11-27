# 文档工具接入总方案

日期：2026-11-27

状态：三个实施阶段均已接入现有工作台。文字助手处理普通对话，Word、PDF、Excel 和 PPTX 任务可按轮路由，也可在输入框的「添加」菜单中选择插件。菜单包含 Word 模板和批量处理，任务结果显示在同一对话界面。其他项目可通过 HTTP API 和 MCP 调用同一套文档工具。

## 1. 目标和总体思路

建设一套可复用的文档工具包：用开源组件处理文件，封装成 AI 可调用的 Tool，再让 AI 完成“读取 → 创建或修改 → 预览 → 检查 → 修正”的过程。

这套工具包应支持当前项目接入，并能供其他项目、API 调用方和 MCP 客户端复用。

能力分工如下：

- Agent 负责理解用户要求、组织内容，并按 Skill 指导选择工具和判断结果。
- Skill 定义何时启动文档流程、各类任务的工具调用顺序、交付标准和失败处理。
- 文件处理组件负责实际读取、创建、修改、转换和渲染文件。
- Tool 接口负责校验参数、调用组件并返回执行结果。
- 检查流程负责验证内容和排版，必要时让 AI 调用工具修正。

仅安装底层组件，并不会自动获得完整的 AI 文档助手体验；还需要接通上述调用和检查流程。

## 2. 接入组件和能力清单

| 组件 | 提供的能力 | 接入建议 |
| --- | --- | --- |
| Pandoc | Markdown、HTML、Word、LaTeX 等格式转换；通过样式参考文件统一导出样式 | 首批接入 |
| python-docx | 创建、读取、修改 Word；操作标题、正文、表格、图片、页眉页脚和样式 | 首批接入，项目已有依赖 |
| pdfplumber | 提取 PDF 的文字、位置和表格内容 | 首批接入，项目已有依赖 |
| pypdf | PDF 合并、拆分、旋转、页面提取、水印及表单处理 | 首批接入 |
| LibreOffice | 将 Word、PPT、Excel 等办公文件排版并导出 PDF | 首批接入，项目已有调用代码 |
| Poppler | 将 PDF 渲染成页面图片，用于预览和检查 | 首批接入，项目已有调用代码 |
| python-pptx | 创建、读取和修改 PPT，包括文字、图片、表格、图表等 | 复用项目现有能力 |
| openpyxl | 读取、创建、修改 Excel；操作单元格、公式、样式、图表等 | 第二阶段接入 |
| Tesseract OCR | 识别扫描版 PDF、截图中的文字；PDF 需先按页渲染 | 第二阶段接入，复用已有图片 OCR 基础 |
| ReportLab | 直接生成 PDF，适合固定版式报告、票据等 | 有此类需求时接入 |

底层组件可以按场景组合，不要求每次任务全部使用。

### 2.1 典型组件组合

| 场景 | 推荐处理方式 |
| --- | --- |
| Markdown 导出 Word | Pandoc，加 Word 样式参考文件 |
| 创建或局部修改 Word | python-docx；高级功能按需补充 OOXML 操作 |
| Word 导出 PDF | LibreOffice |
| PDF 提取文字和表格 | pdfplumber，按需补充 pypdf |
| PDF 合并、拆分、填写表单 | pypdf |
| 办公文件生成页面预览 | LibreOffice 导出 PDF，再由 Poppler 生成图片 |
| 扫描版 PDF 读取 | Poppler 逐页渲染，再调用 Tesseract OCR |
| PPT 创建和编辑 | 复用现有 python-pptx 处理链路 |
| Excel 读写 | openpyxl；需要公式结果时另外安排计算引擎 |
| 固定版式 PDF 生成 | ReportLab |

## 3. 对 AI 暴露的 Tool

底层组件可以很多，对模型提供的接口应保持清楚、稳定。

| Tool | 职责 | 用户需求示例 |
| --- | --- | --- |
| `read_document` | 读取正文、标题、表格、工作表，并保留来源位置 | 读取这份报告，找出预算部分 |
| `create_document` | 根据内容和模板创建 Word、PPT、Excel 等文件 | 生成一份带目录和表格的项目报告 |
| `edit_document` | 修改指定段落、表格、幻灯片或单元格 | 修改第二章标题，保留其他内容 |
| `convert_document` | 按支持的转换路线导出目标格式 | 把这份 Markdown 转成 Word 和 PDF |
| `process_pdf` | 合并、拆分、旋转、提取页面、添加文字水印、填写表单 | 合并这些 PDF，只保留指定页面 |
| `render_document` | 生成 PDF 或页面预览图片 | 预览文档的实际排版 |
| `check_document` | 检查文件结构、内容完整性、可检测的公式错误等 | 检查有没有漏掉章节或表格 |

各 Tool 根据已实现的格式能力注册；不应声明尚未支持的文件类型和操作。

### 3.1 参数设计

- 文件使用项目内的文件 ID 定位，由后端解析为实际存储对象。
- 模板使用模板 ID 定位，统一管理样式和版本。
- 修改操作使用具体对象定位，例如段落 ID、幻灯片中的文本框 ID、工作表名称和单元格地址。
- 转换接口明确支持的输入格式、目标格式和可选参数。
- 修改后生成新版本，保留原文件，方便对比和恢复。

接口示意：

```text
read_document(file_id, options)
create_document(format, content, template_id?)
edit_document(file_id, expected_version, operations)
convert_document(file_id, target_format, options)
process_pdf(file_ids, operation, options)
render_document(file_id, pages?)
check_document(file_id, checks)
```

以上为接口职责示意，具体参数需要在实施时结合当前项目的数据模型确定。

### 3.2 返回结果

工具返回的结果应包含：

- 执行状态和错误信息。
- 生成文件的 ID、类型和下载入口。
- 页面预览或预览引用。
- 修改摘要和版本信息。
- 检查结果、降级说明和未解决的问题。
- 可否重试、是否需要用户补充材料等后续处理信息。

这样既便于模型继续处理，也便于前端展示文件、进度和结果。

## 4. 整体架构

```mermaid
flowchart TD
    A[用户提出文档要求] --> B[项目现有 AI Agent]
    S[文档工作流 Skill] -->|提供流程与验收规则| B
    B -->|按任务调用| C[文档 Tools]
    C --> D[独立文档核心]
    D --> E[开源库和本地程序]
    E --> F[生成文件和页面预览]
    F --> G[程序检查与 AI 查看]
    G -->|需要调整| B
    G -->|完成| H[预览与下载]
    I[其他项目 API 或 MCP 客户端] --> D
```

文件处理逻辑集中在独立文档核心中。项目内部 Tool、普通 HTTP API 和 MCP 都调用同一份核心代码，避免分别维护多套转换逻辑。

### 4.1 接入层

第一阶段通过文档 Skill 接入当前项目已有的 Agent 和 Tool 调用流程。

需要跨项目或跨客户端调用时，再增加：

- HTTP API：供业务项目直接调用。
- MCP 接口：供 Codex 和其他支持 MCP 的 AI 客户端调用。

Tool 是具体功能接口，MCP 是暴露和调用工具的一种标准协议。内部使用不依赖 MCP。

### 4.2 执行和文件管理

- 较慢的转换、渲染和 OCR 任务交给后台任务执行，支持进度、取消和超时。
- 每次任务使用独立工作目录，输出文件与用户、项目和任务关联。
- 复用项目现有的文件存储、任务执行和结果返回机制。
- 本地开发复用共享中间件，新增资源遵守项目数据库、Key 前缀和存储路径隔离规则。
- 第一阶段无需新增搜索引擎或其他中间件。

## 5. 文档 Skill 与任务流程

第一阶段设计一个 `document-workflow` Skill，覆盖 Word 和 PDF 的任务。用户要求读取、创建、局部编辑、转换或预览文档时，Agent 按请求和当前入口选择 Skill。如果用户上传 Word 或 PDF 是为了制作 PPT，继续走现有 PPT 流程。

实施时在 `shared/skills/document-workflow/SKILL.md` 编写触发条件、调用顺序、检查项和停止条件。沿用现有目录登记技能版本、工具列表和输出契约。[Skill 目录](../shared/skills/catalog.json) · [Skill 加载器](../backend/app/modules/agents/skills.py)

Agent 只能调用已注册、Skill 已声明且当前角色有权限的工具。文件归属及版本由后端校验。[角色工具权限](../backend/app/modules/agents/registry.py)

### 5.1 按任务选择工具

| 用户任务 | Skill 指导的调用顺序 |
| --- | --- |
| 读文档、摘要或问答 | `read_document` 读取所需范围，回答时标注段落或页码。 |
| 根据材料生成 Word 报告 | `read_document` → 整理内容并选模板 → `create_document` → 检查和预览。用户同时要 PDF 时，用 `convert_document` 导出，并对同一版本的 PDF 生成预览。 |
| 修改现有 Word | `read_document` 获取目标对象和版本 → `edit_document` 按版本提交指定修改 → 检查差异并预览新版本。遇到版本冲突时重新读取并核对修改目标。 |
| 转换格式或处理 PDF 页面 | `convert_document` 或 `process_pdf` → `check_document` 核对内容、页数或页序，按需预览。 |
| 只看排版 | `render_document` 生成指定页的预览。 |

### 5.2 检查、修正和交付

1. 对生成或修改的文档，先用 `check_document` 核对文件可读性、应有的章节和表格。局部编辑还要检查变更是否在用户指定范围内。
2. 用 `render_document` 渲染实际页面，将页图传给支持图片输入的模型，检查缺字、溢出和表格截断。视觉能力不可用时，交付可用预览并标明未做视觉检查。
3. 对可修正的问题调用 `edit_document`，对新版本重新转换、渲染和检查。通过检查、达到修正预算或确认工具无法继续处理时结束，返回文件版本、预览、检查状态和未解决的问题。

缺指定材料或无法唯一确定编辑位置时，请用户补充。工具报告格式或操作不支持时，说明缺少的能力。应用层记录检查结果和对应版本，据此区分检查通过、部分完成和失败。

普通需求先使用固定 Tool 覆盖。更灵活的临时处理，可在后续阶段评估增加受控 Python 脚本执行能力。

## 6. 当前项目可复用的基础

根据 2026-11-27 的代码分析，项目已有以下能力：

| 现有基础 | 相关代码 | 复用方式 |
| --- | --- | --- |
| Word 解析 | [docx.py](../backend/app/modules/projects/ingest/docx.py) | 整理为通用文档读取适配器 |
| PDF 文字解析 | [pdf.py](../backend/app/modules/projects/ingest/pdf.py) | 复用解析逻辑，补充表格提取和 OCR 路由 |
| 来源结构模型 | [source.py](../backend/app/engine/content/source.py) | 复用章节、表格和来源位置表达 |
| PPTX 生成与导出 | [export.py](../backend/app/modules/decks/router/export.py) | 复用导出与回读检查能力 |
| PPTX 页面预览 | [preview.py](../backend/app/engine/pptx/preview.py) | 将 LibreOffice 和 Poppler 调用整理为通用渲染适配器 |
| AI Tool 执行与结果模型 | [runtime.py](../backend/app/modules/agents/runtime.py) | 复用工具调用、预算控制和结果返回机制 |
| Skill 加载与工具权限 | [skills.py](../backend/app/modules/agents/skills.py)、[registry.py](../backend/app/modules/agents/registry.py) | 接入文档流程指令、版本和角色工具权限 |
| 图片 OCR | [ocr 模块](../backend/app/infrastructure/ocr/__init__.py) | 复用本地识别基础；扫描版 PDF 尚需接通逐页处理 |
| 依赖管理 | [pyproject.toml](../backend/pyproject.toml) | 已包含 python-docx、pdfplumber、python-pptx 等依赖 |

代码存在不代表相关外部程序已经在所有部署环境就绪。实施时需要检查 LibreOffice、Poppler、OCR 语言数据和字体。

主要新增工作包括：

- 通用 Word 创建和编辑。
- Pandoc 格式转换。
- PDF 页面操作和表单处理。
- 统一文档 Tool 接口。
- 文档 Skill 与生成后的检查和修正流程。
- Excel 支持以及扫描版 PDF OCR。

## 7. 分阶段实施

| 阶段 | 实施内容 | 完成后能做什么 |
| --- | --- | --- |
| 第一阶段 Word 和 PDF | 接入文档 Skill，接通读取、创建、简单编辑、转换、预览和检查 | 上传材料，让 AI 按任务选择工具，生成或修改 Word，并导出 PDF |
| 第二阶段 PPT、Excel 和 OCR | 整合现有 PPT 能力，增加 Excel 和扫描件处理 | 处理常用办公文件和扫描材料 |
| 第三阶段跨项目复用 | 提供稳定 API、MCP、模板管理和批量任务 | 多个项目、多个 AI 客户端共用同一套工具 |

第一阶段应优先完成完整流程，再扩大支持格式和操作范围。

### 7.1 验收样例

第一阶段使用真实样例验证：

- 中文长文档的标题、目录、字体和分页。
- 跨页表格、图片、页眉和页脚。
- 对已有 Word 做局部修改，并检查未修改内容是否保留。
- Markdown 转 Word、Word 转 PDF 的内容完整性。
- 生成文件能否被目标办公软件打开。
- 渲染后的页面是否有文字溢出、缺字、表格截断等问题。
- 失败和取消后能否返回明确结果并清理本次临时资源。
- 核对 Skill 的实际调用记录。摘要任务只读取，局部编辑先读取版本再修改，生成任务记录检查结果。视觉检查不可用或达到修正预算时，交付状态如实反映已完成的步骤。

已通过回归验证的样例包括中文分页、跨页表格、Word 局部修改、重新导出修正后的 PDF、扫描表格识别、PPT 表格和组合内图片及分类图表修改、Excel 跨表公式及错误值、按指定模板版本生成、批量取消，以及 MCP 客户端上传和查询任务结果。内置浏览器验证了同一「添加」菜单中的插件、模板和批量入口。

## 8. 能力边界和部署要求

### 8.1 格式转换

格式转换不能保证无损还原。复杂表格、特殊字体、图表和精细排版需要实际验证。

Pandoc 适合结构化内容转换。精细修改已有 Word 应优先使用 python-docx 或专门的 OOXML 操作，避免整份文档反复转换导致样式丢失。Markdown、HTML 和 LaTeX 可转成 DOCX 或 PDF。HTML 和 LaTeX 按文档结构转换，保留标题、正文和可识别的结构。

### 8.2 PDF

PDF 主要保存页面呈现结果，通常缺少完整的语义结构。提取内容后重新生成 Word 可行，但不能保证复原版式。

扫描件使用 OCR。边框清晰的规则表格可返回单元格和相对于页面的位置。无边框、合并单元格或倾斜扫描件可能只返回识别文字。

### 8.3 Excel

通过 LibreOffice Calc 重算支持的本地工作簿公式。结果写入原公式的缓存，保留工作簿其他内容。支持范围包括常见聚合、条件、查找、日期和文本函数，限 50,000 个单元格。数组公式、外部引用和未登记函数不支持重算。

### 8.4 检查能力

程序检查适合验证章节、表格、页数、文件结构和已知错误；AI 视觉检查适合发现可见排版问题。

两种检查都不能保证自动发现所有问题，重要文档应支持用户预览和人工确认。

### 8.5 离线使用

文件解析、创建、转换、渲染和 OCR 可以离线运行，前提是程序、字体、模板和 OCR 语言数据已准备齐全。

AI 写作和视觉检查能否离线，取决于模型部署方式。使用云端模型时仍需要联网。

### 8.6 运行和授权

工具只访问当前任务授权的输入、模板和输出资源，调用本地程序时使用明确参数和执行限制。转换服务应限制输入大小、页数、执行时间和并发量。

组件按各自许可证使用和分发。python-docx、python-pptx、openpyxl 等使用 MIT 许可证，pypdf 使用 BSD-3-Clause，Pandoc 使用 GPL；最终分发前应按锁定版本核对许可证和附带依赖。

Codex 专用文档接口和当前环境中的专用文档引擎，其独立使用及分发授权尚未确认。本方案使用公开组件实现对应能力，不依赖复制 Codex 运行环境。

## 9. 推荐起步范围

先由 `document-workflow` Skill 接通 Word 和 PDF 的完整流程：

```text
读取材料 → AI 整理内容 → 创建或修改 Word
                         ↓
                   导出 PDF 和预览
                         ↓
                   检查并按需修正
                         ↓
                       下载文件
```

首批组件为 Pandoc、python-docx、pdfplumber、pypdf、LibreOffice 和 Poppler。复用现有 PPT 和 AI Tool 基础，后续增加 Excel、扫描件 OCR 以及 MCP 接口。

## 10. 接入与使用

### 10.1 现有工作台

- 从对话输入框的「添加」选择文档、PDF、表格或演示文稿插件，再上传文件和输入要求。
- 从「Word 模板」上传 DOCX，或选择自己的模板。更新模板会建立新版本，已提交的任务使用提交时选定的版本。
- 从「批量处理文件」上传 2–8 个文件。每个文件独立执行同一条指令。界面显示每项进度和结果，并可取消未完成的任务。

### 10.2 HTTP API

接口前缀为 `/api/v1/documents`，每次请求使用登录返回的 Bearer Token。文件、模板和执行结果按该账户隔离。

| 请求 | 用途 |
| --- | --- |
| `POST /files` | 通过 multipart 的 `file` 字段上传文件，取得文件 ID |
| `GET /operations` | 获取七个直接操作的 `arguments` JSON Schema |
| `POST /operations` | 提交确定性的文件操作，使用 `request_key`、`operation`、`arguments` 和 `file_ids` |
| `POST /runs` | 提交自然语言 Agent 任务，使用 `request_key`、`mode`、`instruction` 和可选文件 |
| `GET /runs/{id}` | 查询进度、结果、错误、检查和预览信息 |
| `POST /runs/{id}/cancel` | 取消当前任务 |
| `GET /files/{id}/download` | 下载产物 |
| `GET /runs/{id}/previews/{file_id}/{page}` | 下载指定页的 PNG 预览 |
| `GET /templates`、`POST /templates` | 浏览目录或登记已有 DOCX 为模板 |
| `GET /templates/{id}/versions`、`POST /templates/{id}/versions` | 浏览版本或按 `expected_version` 追加版本 |
| `GET /batches`、`POST /batches` | 浏览最近批次或提交 1–8 个独立任务 |
| `GET /batches/{id}`、`POST /batches/{id}/cancel` | 查询全部任务或取消未完成项 |

任务和批次提交返回 HTTP 202。使用 UUID 作为 `request_key`，同一账户以相同参数重试会返回已有任务，更换参数会返回 HTTP 409。批次中的每个任务需要独立的请求标识。直接操作通过 `result.data` 返回工具结果，可以按需单独调用检查和渲染。Agent 任务按工作流自动复检，最多尝试两轮候选文件修正。

例如，上传 PDF 后提交文字水印操作。两个 UUID 分别替换为本次请求标识和上传得到的文件 ID。

```json
{
  "request_key": "c5db49cb-d95a-4030-a319-1685c86d6acb",
  "operation": "process_pdf",
  "file_ids": ["8aea4555-53f5-4ae9-9f74-f7980820c2f8"],
  "arguments": {
    "file_ids": ["8aea4555-53f5-4ae9-9f74-f7980820c2f8"],
    "operation": "watermark",
    "options": {"pages": [1], "watermark_text": "内部审阅", "watermark_opacity": 0.25}
  }
}
```

### 10.3 MCP

在 `backend/` 目录执行 `uv sync --extra documents-mcp` 安装客户端桥接依赖。将 `backend/.venv/bin/python -m app.modules.documents.mcp_server` 配置为 MCP 客户端的 stdio 命令，使用绝对解释器路径。给该进程设置 `DOCUMENT_API_URL` 和 `DOCUMENT_ACCESS_TOKEN`。本地接口为 `http://localhost:39173/api/v1/documents`，远端使用 HTTPS。令牌由调用者通过进程环境提供。

典型调用顺序为 `document_upload` → `document_operations` → `document_execute` → `document_status`。还可以提交自然语言任务、查询模板、启动和取消批次。文件下载使用同一个 HTTP API。

## 11. 参考资料

- [Pandoc 官方手册](https://pandoc.org/MANUAL.html)
- [python-docx 文档](https://python-docx.readthedocs.io/en/latest/)
- [pdfplumber 项目](https://github.com/jsvine/pdfplumber)
- [pypdf 文档](https://pypdf.readthedocs.io/en/stable/)
- [LibreOffice 项目](https://www.libreoffice.org/)
- [Poppler 项目](https://poppler.freedesktop.org/)
- [python-pptx 文档](https://python-pptx.readthedocs.io/en/latest/)
- [openpyxl 公式说明](https://openpyxl.readthedocs.io/en/stable/simple_formulae.html)
- [Tesseract OCR 项目](https://github.com/tesseract-ocr/tesseract)
- [ReportLab 项目](https://www.reportlab.com/)
