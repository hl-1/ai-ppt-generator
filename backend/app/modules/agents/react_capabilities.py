"""Executable role capabilities shared by discovery, delegation and Tool binding."""

# stage: (role, executable tool, description)
CAPABILITIES = {
    "flowchart": ("design", "generate_flowchart", "按来源构造并校验流程图候选"),
    "visual_assets": ("design", "plan_visual_assets", "规划并检索所需视觉素材"),
    "outline_proposal": (
        "coordinator",
        "generate_outline_proposal",
        "提出页数与结构方案，等待用户确认",
    ),
    "outline_draft": ("coordinator", "generate_outline", "生成并保存可编辑的结构大纲"),
    "content_baseline": ("coordinator", "build_content_baseline", "建立共享事实、术语与视觉规范"),
    "content_plan_review": ("reviewer", "review_content_plan", "独立审核整稿规划与共享事实"),
    "content_batch": ("content", "draft_page_content", "最多三页的正文、讲稿与构图候选"),
    "content_batch_review": ("reviewer", "review_deck", "审核指定版本的分片内容与来源"),
    "dependency_review": ("reviewer", "review_page_dependencies", "审核关联页面的数字、对比与推导"),
    "content_research": ("researcher", "search_project_sources", "按需补充当前页面的证据"),
    "approved_content": ("content", "read_approved_content", "读取通过审核的冻结文案"),
    "plan": ("coordinator", "plan_collaboration", "总结原生稿件目标和术语"),
    "evidence": ("researcher", "search_project_sources", "检索本任务需要的证据"),
    "content": ("content", "draft_page_content", "生成指定原生页面的内容候选"),
    "design": ("design", "draft_page_design", "为冻结内容生成原生布局"),
    "assets": ("design", "generate_slide_image", "解析原生页面素材候选"),
    "visual_system": ("design", "plan_deck_design", "读取共享视觉系统"),
    "visual_plan": ("design", "plan_visual_slide", "根据审核定稿组装本页视觉方案"),
    "image": ("design", "generate_slide_image", "为通过审核的指定页面生成图片"),
    "review_image": ("reviewer", "review_visual_slide", "独立检查指定图片版本"),
    "sample_review": ("reviewer", "review_deck", "复核已有代表样张"),
    "review": ("reviewer", "review_deck", "审核当前完整交付清单"),
}

CONTROL_TOOLS = {"list_capabilities", "load_skill", "submit_result", "read_task_artifact"}
COORDINATOR_TOOLS = {"delegate_task", "get_task_results", "request_review"}


def stages_for(root):
    phase = root.input.get("workflow_phase")
    if phase:
        return {phase}
    if root.input.get("preparation_only"):
        return {
            "content_baseline",
            "content_plan_review",
            "content_batch",
            "content_batch_review",
            "dependency_review",
            "content_research",
        }
    if root.skill_name == "slide-writing":
        return {
            "plan",
            "evidence",
            "content",
            "design",
            "assets",
            "review",
            "flowchart",
            "visual_assets",
        }
    return set(CAPABILITIES) - {
        "outline_proposal",
        "outline_draft",
        "plan",
        "evidence",
        "content",
        "design",
        "assets",
    }
