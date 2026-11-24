import copy

from app.modules.outlines.inputs import project_input_signature
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.models import Project, ProjectSource
from app.modules.projects.titles import project_display_title, refresh_draft_title

URL = "https://java.agentscope.io/v2/zh/docs/harness/workspace"


def project(title, *, heading="工作区（Workspace）", text=None, cover=None):
    value = Project(
        title=title,
        status="draft",
        audience=None,
        tone="professional",
        sources=[
            ProjectSource(
                kind="text",
                sections=[
                    {
                        "level": 0,
                        "heading": None,
                        "text": text or f"{URL} 根据这个生成 PPT",
                        "locator": "第 1 段",
                    },
                    {
                        "level": 1,
                        "heading": heading,
                        "text": "工作区保存智能体的定义、知识和技能。",
                        "locator": f"网页来源：{URL}｜第 1 段",
                    },
                ],
            )
        ],
        outline=ProjectOutline(status="confirmed", pages=[{"page_role": "cover", "title": cover}])
        if cover
        else None,
    )
    return value


def test_legacy_url_names_prefer_authored_cover_without_changing_frozen_inputs():
    value = project(f"{URL} 根据这个"[:60], cover="Workspace 两层读取")
    before = project_input_signature(value)
    sources = copy.deepcopy(value.sources[0].sections)
    assert value.display_title == "Workspace 两层读取"
    assert project_input_signature(value) == before
    assert value.sources[0].sections == sources
    assert value.title.startswith("https://")


def test_extracted_heading_names_a_new_url_draft_before_outline_generation():
    value = project("网页内容解读")
    refresh_draft_title(value)
    assert value.title == "工作区 Workspace"


def test_manual_title_is_preserved_even_when_cover_and_material_differ():
    value = project("研发团队内部分享", cover="Workspace 两层读取")
    assert project_display_title(value) == "研发团队内部分享"
    refresh_draft_title(value)
    assert value.title == "研发团队内部分享"


def test_subject_words_are_not_mistaken_for_generation_commands():
    value = project("生成式 AI 的发展趋势", cover="理解工作区")
    assert value.display_title == "生成式 AI 的发展趋势"


def test_document_text_is_not_treated_as_a_user_naming_instruction():
    value = project("upload_20261124", text="示例中的标题为《不要使用这个标题》")
    value.sources[0].kind = "document"
    value.sources[0].filename = "upload_20261124.md"
    assert value.display_title == "工作区 Workspace"


def test_confirmed_project_title_is_never_rewritten():
    value = project(URL, cover="理解工作区")
    refresh_draft_title(value)
    assert value.title == URL


def test_explicit_title_request_wins_over_inferred_cover():
    value = project(
        URL, text=f"根据 {URL} 生成 PPT，标题为《智能体的长期记忆》", cover="理解工作区"
    )
    assert value.display_title == "智能体的长期记忆"


def test_source_heading_beats_navigation_and_request_scaffolding():
    value = project(URL, heading="目录")
    value.sources[0].sections += [
        {"level": 1, "heading": "# 工作区与智能体状态", "text": "事实与状态的边界。"},
    ]
    assert value.display_title == "工作区与智能体状态"


def test_document_uses_real_heading_instead_of_upload_filename():
    value = project("upload_20261124", heading="2026 年技术发展趋势")
    value.sources[0].filename = "upload_20261124.md"
    assert value.display_title == "2026 年技术发展趋势"


def test_request_only_input_is_cleaned_and_failed_extraction_never_becomes_title():
    value = project(
        "请帮我生成一份关于智能体长期记忆的 PPT",
        heading="404 Not Found",
        text="请帮我生成一份关于智能体长期记忆的 PPT",
    )
    assert value.display_title == "智能体长期记忆"
    value = project(URL, heading=None, text=f"{URL} 根据这个")
    assert value.display_title == "网页内容解读"


def test_long_extracted_titles_are_short_but_manual_titles_are_not_truncated():
    value = project(
        URL,
        heading="工作区与智能体长期记忆的组织方式及其在多轮会话中的状态持久化与知识管理实践" * 2,
    )
    assert len(value.display_title) <= 41
    assert all(char.isalnum() or char.isspace() for char in value.display_title)
    title = "研发团队内部分享：" + "技术实践" * 15
    value.title = title
    assert value.display_title == title
