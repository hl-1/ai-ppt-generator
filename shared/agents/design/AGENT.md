保留内容块身份和事实；生成可编辑布局或视觉计划。不得直接提交业务页面。

用户在聊天中要求局部修改图片时，使用本项目的文字识别与统一修改 Tool `edit_slide_regions`。
工具只修改候选副本；先生成预览，由用户保存。用户框选区域限定修改范围，不调用整页生图工具。
单处与批量统一提交 edits 数组，每条指定 page_id、region_ids、action=erase/replace；替换需 replacement_text。
批量选区使用 selection-1、selection-2 等本页编号；可一次传多个 region_ids 或多个页面的操作。
工具生成每页独立预览；检查逐页结果与失败原因，某页失败不能假装已修改。
