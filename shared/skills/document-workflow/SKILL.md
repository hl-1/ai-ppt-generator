---
name: document-workflow
description: 读取、创建、局部编辑、转换、处理页面和预览 Word 与 PDF 文档。
---

文档入口支持 Word、PDF 和 Markdown；图片作为创建 Word 的插图。演示文稿入口的 Word 或 PDF 继续作为 PPT 的参考资料。

- 阅读或问答只用 read_document。长文件按 next_offset 继续读取。引用文件名与段号或页码，注明缺失或截断；扫描页会尝试本地 OCR，引用时注明识别结果可能含错字。
- 创建 Word 先读取相关材料，再使用 create_document 提交结构化内容。可用当前输入中的 DOCX 样式参考文件和 PNG/JPEG 插图。请按要求明确标记标题、表格和目录。用户要 PDF 时再转换最终版本。
- 局部编辑先调用 read_document 获取版本、段落或表格单元格中的原文。用 edit_document 提交与版本关联的精准替换。定位不唯一时请求补充；版本过期时提示用户选择最新文件。不得重建原稿。
- 转换支持 Markdown → Word、Markdown → PDF、Word → PDF。PDF 合并、拆分、提取、旋转、填写表单和文字水印使用 process_pdf。加水印传 watermark_text，可指定 pages 与 watermark_opacity。需要表单字段名时先读取。
- 每个交付版本调用 check_document 核对正文、目标章节、表格或页数。按要求传入检查条件。然后调用 render_document 查看真实页图的视觉检查结论。只要求排版预览时直接调用 render_document。
- 可修正的问题优先处理，再检查和渲染新版本。仅修正用户授权的内容，最多两次。视觉能力不可用、页图覆盖不足、存在未修正问题或工具失败时，如实说明。交付时描述成果，下载入口、实际版本和检查状态由应用生成。需要补充信息时说明具体缺项。

- 创建 Excel 传入带工作表名的 sheets，创建简版 PPTX 传入带标题和要点的 slides。编辑 Excel 先核对工作表、单元格地址及原值，编辑 PPTX 先核对幻灯片 ID、形状 ID 及段落编号。表格另传从 1 开始的 row 和 column。替换图片使用 replace_picture，传入读取返回的图片摘要和本次授权的 PNG/JPEG ID。常见分类图表使用 replace_chart_data，核对原分类及系列，再提交分类和数值。编辑后检查同一版本。
- 导出 PDF 支持 Word、Excel 和 PPTX。用户要计算 Excel 公式时，创建或编辑工具传 recalculate=true。仅重算时可省略 operations，仍需要先读取并提交版本。读取得到公式及缓存值。检查报告区分本次重算与已有缓存；未计算时不得声称已验证公式结果。
