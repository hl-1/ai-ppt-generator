from __future__ import annotations

import json

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import ValidationError

from app.engine.content.content_density import density_prompt_block
from app.engine.content.slide_draft import FlexSlideDraft, SlideDraft
from app.engine.layout.flex_layout import iter_leaf_block_ids
from app.engine.layout.flex_normalize import normalize
from app.engine.layout.flex_presets import BlockRef, seed_layout_for_blocks
from app.engine.layout.layout import Layout, Slot, get_layout
from app.infrastructure.llm.base import SlideGenerationInput
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.errors import InvalidModelOutputError, InvalidSlideOutputError
from app.infrastructure.llm.topic import TOPIC_SCOPE_RULES
from app.modules.travel.planning import TRAVEL_WRITING_RULES


class DeepSeekSlideGenerator:
    """把一页大纲展开成填进布局槽位的正文内容。

    槽位与容量上限直接写进提示词：布局是硬约束，与其事后裁剪
    模型写超的内容，不如一开始就把可用空间告诉它。
    """

    def __init__(
        self,
        *,
        model: BaseChatModel | None = None,
        api_key: str = "",
        chat: StructuredChatClient | None = None,
    ) -> None:
        if chat is not None:
            self._chat = chat
        elif model is not None:
            self._chat = StructuredChatClient(model=model, api_key=api_key)
        else:
            raise TypeError("需要 model 或 chat")

    async def generate(self, payload: SlideGenerationInput) -> SlideDraft | FlexSlideDraft:
        if payload.travel_context and payload.travel_page:
            from app.modules.travel.page_render import render_travel_page

            return render_travel_page(payload)
        if payload.travel_context:
            from app.modules.travel.slides import (
                booking_slide,
                conditions_slide,
                is_itinerary_page,
                itinerary_slide,
                video_advice_slide,
            )

            if is_itinerary_page(payload.page_title):
                return itinerary_slide(payload)
            if payload.page_title == "出行条件与安排总览":
                return conditions_slide(payload)
            if payload.page_title == "预约待办与出发前核对":
                return booking_slide(payload)
            if payload.page_title == "住宿、餐饮与游览建议":
                return video_advice_slide(payload)
        if (
            payload.travel_context
            and payload.page_role == "cover"
            and payload.layout_mode == "flex"
        ):
            from app.modules.travel.slides import cover_slide

            return cover_slide(payload)
        if payload.travel_context and payload.page_title == "预算与缺价项目":
            from app.modules.travel.slides import budget_slide

            return budget_slide(payload)
        if payload.layout_mode == "flex":
            return await self._generate_flex(payload)
        return await self._generate_fixed(payload)

    async def _generate_fixed(self, payload: SlideGenerationInput) -> SlideDraft:
        layout = get_layout(payload.layout_id)
        try:
            draft = await self._chat.complete(
                SlideDraft,
                system=self._system_prompt(layout)
                + (TOPIC_SCOPE_RULES if payload.topic_mode else ""),
                user=self._user_prompt(payload, layout),
                purpose="生成页面内容",
            )
        except (InvalidModelOutputError, ValidationError) as error:
            raise InvalidSlideOutputError("模型返回的页面 JSON 不符合约定结构") from error

        self._validate_draft(draft, layout)
        return draft

    async def _generate_flex(self, payload: SlideGenerationInput) -> FlexSlideDraft:
        try:
            draft = await self._chat.complete(
                FlexSlideDraft,
                system=self._flex_system_prompt(payload),
                user=self._flex_user_prompt(payload),
                purpose="生成灵活布局页面",
            )
        except (InvalidModelOutputError, ValidationError) as error:
            raise InvalidSlideOutputError("模型返回的灵活布局 JSON 不符合约定结构") from error

        return self._finalize_flex_draft(draft, payload)

    def _finalize_flex_draft(
        self, draft: FlexSlideDraft, payload: SlideGenerationInput
    ) -> FlexSlideDraft:
        """规范化布局树并校验叶子与块 id；不一致或规范化异常时回退为预设种子树。"""
        block_ids = {block.id for block in draft.blocks}
        if len(block_ids) != len(draft.blocks):
            raise InvalidSlideOutputError("内容块 id 重复")

        def with_seeded_tree() -> FlexSlideDraft:
            refs = [BlockRef(id=block.id, type=block.type) for block in draft.blocks]
            seeded = seed_layout_for_blocks(
                refs,
                page_role=payload.page_role,
                key_points=list(payload.key_points),
            )
            return draft.model_copy(update={"layout_tree": seeded})

        try:
            # normalize 是纯变换，无稳定领域异常类型；宽捕获以保留「树异常 → 种子」降级
            tree = normalize(draft.layout_tree)
        except Exception:
            return with_seeded_tree()

        leaf_ids = set(iter_leaf_block_ids(tree))
        if leaf_ids != block_ids:
            return with_seeded_tree()
        return draft.model_copy(update={"layout_tree": tree})

    def _system_prompt(self, layout: Layout) -> str:
        return (
            "你是 PPT 正文撰写助手。必须只输出一个 JSON 对象，不要 Markdown，不要额外说明。\n"
            'JSON 结构必须为：{"blocks":[...],"speaker_notes":"..."}\n'
            "blocks 中每个元素都必须带 slot_id 与 type，并按类型提供对应字段：\n"
            '- text: {"slot_id":"title","type":"text","text":"..."}\n'
            '- bullets: {"slot_id":"body","type":"bullets","items":["...","..."]}\n'
            '- image: {"slot_id":"visual","type":"image","alt":"这张图应该表达什么"}\n'
            '- kpi: {"slot_id":"kpi_1","type":"kpi","value":"37%","label":"...","note":"..."}\n'
            '- table: {"slot_id":"body","type":"table","header":["..."],"rows":[["..."]]}\n'
            '- chart: {"slot_id":"visual","type":"chart","chart_type":"bar",'
            '"categories":["..."],"series":[{"name":"...","values":[1,2]}],"unit":"%"}\n'
            '- diagram: {"slot_id":"visual","type":"diagram","diagram_type":"flow",'
            '"nodes":[{"id":"n1","title":"步骤一","desc":"...","status":"default"},'
            '{"id":"n2","title":"步骤二","desc":"...","status":"default"}],'
            '"edges":[{"source":"n1","target":"n2","label":"下一步"}]}\n'
            '- cards: {"slot_id":"body","type":"cards",'
            '"items":[{"title":"...","desc":"...","icon":"💡"}]}\n'
            '- callout: {"slot_id":"note","type":"callout","text":"...","icon":null,'
            '"variant":"note"}\n'
            "硬性约束：\n"
            "diagram 只输出 nodes 和 edges，禁止输出 mermaid 源码；源码由服务端生成。"
            "所有字符串中的换行、引号必须按 JSON 规则转义。\n"
            "1. 只能使用下面列出的 slot_id，每个槽位最多出现一次，必填槽位不得缺失。\n"
            "2. 每个槽位只能使用它声明接受的 type。\n"
            "3. 遵守槽位容量，保留必要证据与留白；不要为填满页面增加文字。\n"
            "4. 正文使用中文，写具体结论与事实，不写「本页介绍……」这类空话。\n"
            "5. 数字必须来自给定来源，缺少数据时不要编造，改用文字表述。\n"
            "6. speaker_notes 用 2–3 句话给出讲稿提示。\n"
            "7. 不要生成来源说明块，不要在画布上写“来源：...”或 S1:1 这类引用编号。\n"
            "8. 简单的先后步骤、五步推进路径、阶段清单、输入-处理-输出必须使用 "
            "cards、bullets 或 numbered steps；显式指定 flow 允许线性流程。其他页面只有分流、判断、"
            "并行、异常、审批、驳回、汇聚等关系时才使用 flow diagram。\n"
            f"本页布局为 {layout.id}（{layout.name}）：{layout.usage}"
        )

    def _flex_system_prompt(self, payload: SlideGenerationInput) -> str:
        return _FLEX_SYSTEM_PROMPT + _page_directives(payload)

    def _user_prompt(self, payload: SlideGenerationInput, layout: Layout) -> str:
        body = {
            "deck_title": payload.deck_title,
            "topic_mode": payload.topic_mode,
            "topic_request": payload.topic_request,
            "travel_context": payload.travel_context,
            "audience": payload.audience,
            "tone": payload.tone,
            "content_density": payload.content_density,
            "page_role": payload.page_role,
            "narrative_role": payload.narrative_role,
            "evidence_kind": payload.evidence_kind,
            "visual_type": getattr(payload, "visual_type", "auto"),
            "blueprint": payload.blueprint.model_dump(),
            "key_message": payload.key_message,
            "evidence": [item.model_dump() for item in payload.evidence],
            "previous_draft": payload.previous_draft,
            "page": {
                "position": payload.position,
                "total_pages": payload.total_pages,
                "title": payload.page_title,
                "objective": payload.objective,
                "key_points": payload.key_points,
            },
            "neighbor_titles": payload.neighbor_titles,
            "other_pages": payload.other_page_briefs if payload.topic_mode else [],
            "slots": [_slot_spec(slot) for slot in layout.slots],
            "sections": [s.model_dump(mode="json") for s in payload.sections],
        }
        prompt = (
            "请为以下页面生成正文 JSON。\n"
            + density_prompt_block(
                payload.content_density, payload.page_role, payload.evidence_kind
            )
            + "\n"
            f"{_enterprise_writing_rules(payload)}\n"
            f"{TRAVEL_WRITING_RULES if payload.travel_context else ''}"
            f"{json.dumps(body, ensure_ascii=False)}"
        )
        if payload.issues:
            prompt += (
                "\n上一次生成存在以下问题，请只修正这些问题并保持其余内容稳定："
                "若内容空泛，请补充已有证据；重复细节可精简或移至讲稿，勿超槽位上限。\n"
                + "\n".join(f"- {issue}" for issue in payload.issues)
            )
        return prompt

    def _flex_user_prompt(self, payload: SlideGenerationInput) -> str:
        body = {
            "deck_title": payload.deck_title,
            "topic_mode": payload.topic_mode,
            "topic_request": payload.topic_request,
            "travel_context": payload.travel_context,
            "audience": payload.audience,
            "tone": payload.tone,
            "content_density": payload.content_density,
            "page_role": payload.page_role,
            "narrative_role": payload.narrative_role,
            "evidence_kind": payload.evidence_kind,
            "visual_type": getattr(payload, "visual_type", "auto"),
            "blueprint": payload.blueprint.model_dump(),
            "key_message": payload.key_message,
            "evidence": [item.model_dump() for item in payload.evidence],
            "previous_draft": payload.previous_draft,
            "page": {
                "position": payload.position,
                "total_pages": payload.total_pages,
                "title": payload.page_title,
                "objective": payload.objective,
                "key_points": payload.key_points,
            },
            "neighbor_titles": payload.neighbor_titles,
            "other_pages": payload.other_page_briefs if payload.topic_mode else [],
            "layout_template": payload.layout_template,
            "hint_layout_id": payload.layout_id,
            "visual": payload.visual_hint,
            "sections": [s.model_dump(mode="json") for s in payload.sections],
        }
        prompt = (
            "请为以下页面生成灵活布局正文 JSON（blocks + layout_tree）。\n"
            + density_prompt_block(
                payload.content_density, payload.page_role, payload.evidence_kind
            )
            + "\n"
            f"{_enterprise_writing_rules(payload)}\n"
            f"{TRAVEL_WRITING_RULES if payload.travel_context else ''}"
            f"{json.dumps(body, ensure_ascii=False)}"
        )
        if payload.issues:
            prompt += (
                "\n上一次生成存在以下问题，请只修正这些问题并保持其余内容稳定："
                "若内容空泛，请补充已有证据；重复细节可精简或移至讲稿，保留核心证据。\n"
                + "\n".join(f"- {issue}" for issue in payload.issues)
            )
        return prompt

    def _validate_draft(self, draft: SlideDraft, layout: Layout) -> None:
        # 结构性错误在这里就拦掉，避免把非法槽位写进数据库再靠渲染兜底
        seen: set[str] = set()
        for block in draft.blocks:
            slot = layout.slot_by_id(block.slot_id)
            if slot is None:
                raise InvalidSlideOutputError(f"布局 {layout.id} 不存在槽位 {block.slot_id}")
            if block.slot_id in seen:
                raise InvalidSlideOutputError(f"槽位 {block.slot_id} 被重复填充")
            if block.type not in slot.accepts:
                raise InvalidSlideOutputError(
                    f"槽位 {slot.id} 只接受 {'、'.join(slot.accepts)}，实际为 {block.type}"
                )
            seen.add(block.slot_id)

        missing = [slot.id for slot in layout.slots if slot.required and slot.id not in seen]
        if missing:
            raise InvalidSlideOutputError(f"必填槽位缺少内容：{'、'.join(missing)}")


_FLEX_SYSTEM_PROMPT = (
    "你是 PPT 正文与灵活排版助手。必须只输出一个 JSON 对象，不要 Markdown，不要额外说明。\n"
    'JSON 结构必须为：{"blocks":[...],"layout_tree":{...},"speaker_notes":"..."}\n'
    "blocks 使用本地 id（如 b1、title、body），每个元素带 id 与 type：\n"
    '- text: {"id":"title","type":"text","text":"..."}\n'
    '- bullets: {"id":"body","type":"bullets","items":["...","..."]}\n'
    '- image: {"id":"visual","type":"image","alt":"这张图应该表达什么"}\n'
    '- kpi: {"id":"kpi_1","type":"kpi","value":"37%","label":"...","note":"..."}\n'
    '- table: {"id":"table","type":"table","header":["..."],"rows":[["..."]]}\n'
    '- chart: {"id":"chart","type":"chart","chart_type":"bar",'
    '"categories":["..."],"series":[{"name":"...","values":[1,2]}],"unit":"%"}\n'
    '- financial_table: {"id":"financial_table","type":"financial_table","unit":"RMB Mil",'
    '"columns":["1H2025","1H2026"],"rows":[{"label":"Operating revenue",'
    '"values":["543,769","538,035"],"emphasis":true}],"highlight_columns":[1]}\n'
    '- waterfall: {"id":"waterfall","type":"waterfall","unit":"€bn",'
    '"items":[{"label":"Net debt Q2","value":44.1,"kind":"start"},'
    '{"label":"Operating cash flow","value":4.5,"kind":"increase"},'
    '{"label":"Net debt Q3","value":37.5,"kind":"total"}],'
    '"callouts":[{"item_index":1,"title":"Therein:","lines":["Inventories -0.2"]}],'
    '"end_badge":"Cash & cash equiv. €12.0bn"}\n'
    '- combo_chart: {"id":"combo","type":"combo_chart","categories":["1H2025","1H2026"],'
    '"bars":[{"name":"Net profit","values":[84235,78934]}],'
    '"lines":[{"name":"Margin","values":[34.2,32.3]}],"unit":"RMB Mil",'
    '"line_unit":"%","annotations":["-6.3%"]}\n'
    '- diagram: {"id":"diagram","type":"diagram","diagram_type":"flow",'
    '"nodes":[{"id":"n1","title":"步骤一","desc":"...","status":"default"},'
    '{"id":"n2","title":"步骤二","desc":"...","status":"default"}],'
    '"edges":[{"source":"n1","target":"n2","label":"下一步"}]}\n'
    '- cards: {"id":"cards","type":"cards",'
    '"items":[{"title":"...","desc":"...","icon":"💡"}]}\n'
    '- callout: {"id":"note","type":"callout","text":"...","icon":null,'
    '"variant":"note"}\n'
    "callout 只用于行动建议、提醒或关键判断，variant 必须为 note；"
    "不要生成来源说明块。cards 适合「小标题+描述」要点组。\n"
    "layout_tree 是嵌套的 row/column/block 树，不含坐标：\n"
    '- 容器: {"type":"row"|"column","id":"...","gap_pt":16,"grow":1,'
    '"ratios":[50,50],"children":[...]}\n'
    '- 叶子: {"type":"block","id":"leaf-xxx","block_id":"<对应 blocks[].id>",'
    '"grow":1,"text_style":"title"|"body"|"bullet"|null,"bleed":false}\n'
    "内容默认渲染在页面安全区内（四周留边）；bleed 只给封面/章节页贴边的整幅"
    "image/chart 使用，让它顶到画布边缘，文字块一律不得设 bleed。\n"
    "硬性约束：\n"
    "diagram 只输出 nodes 和 edges，禁止输出 mermaid 源码；源码由服务端生成。"
    "所有字符串中的换行、引号必须按 JSON 规则转义。\n"
    "1. layout_tree 所有叶子的 block_id 必须与 blocks[].id 一一对应，不多不少。\n"
    "2. ratios 仅用于 row，且取值来自 {33,38,50,62,67}，两列之和应为 100。\n"
    "3. 嵌套深度不超过 3；同一 row 最多 4 个子节点。\n"
    "4. grow 建议在 0.25–4；标题类 text_style 用 title/subtitle，grow 宜偏小。\n"
    "5. 正文使用中文，写具体结论与事实；数字须来自给定来源。\n"
    "6. speaker_notes 用 2–3 句话给出讲稿提示。\n"
    "7. 按证据形态组织标题与主体：图表、流程、指标、对比或定性说明，"
    "不强制添加要点列表、KPI 或装饰性图片；让核心证据占据主要空间。\n"
    "8. 财务对比优先使用 financial_table、waterfall 或 combo_chart；"
    "这些高级块必须绑定来源中的真实数字，不能编造数据。"
    "简单顺序步骤、五步推进路径、阶段清单和输入-处理-输出使用 cards、bullets 或 "
    "numbered steps；显式指定 flow 允许线性流程。其他页面只有分流、判断、并行、异常、"
    "审批、驳回或汇聚关系才使用 flow diagram。"
    "不要在画布上写“来源：...”或 S1:1 这类引用编号；引用信息只放在 speaker_notes。"
)


def _page_directives(payload: SlideGenerationInput) -> str:
    """逐页追加的硬约束。

    配图与版式骨架都是"整份看才成立"的节奏，各页并发生成时互相看不见，
    所以由编排层提前分配好、在这里落成本页不可商量的命令。
    """
    rules: list[str] = []
    rules.append(
        "已确认的 page 是本页内容依据：主标题逐字使用 page.title，"
        "正文围绕 objective、key_message 和 key_points 展开，保留各要点的含义、数字和口径；"
        "不得替换成其他主题或其他页面的内容。"
    )
    if payload.page_role == "toc":
        rules.append(
            "目录使用简短章节标题和一句说明，章节标题不超过 16 字，说明不超过 32 字；"
            "标题置顶，目录项按编号纵向或两列排列。"
        )
    elif payload.narrative_role in {"executive_summary", "summary", "decision"}:
        rules.append(
            "本页呈现核心判断、2–3 项支撑结果和下一步；决策页明确呈现 blueprint 中的决策请求、"
            "建议、依据与取舍。负责人、期限和资源金额只使用材料中已给定的信息。"
        )
    if payload.evidence_kind in {"trend", "chart", "comparison", "composition"}:
        rules.append(
            "图表必须覆盖本页 evidence 中与结论相关的各指标；不同单位分别成图或使用组合图。"
            "提供 2–3 条具体解读，分别说明结果、业务影响和材料支持的下一步，使用短句。"
        )
    if payload.visual_hint:
        rules.append(
            f"本页必须包含且仅包含一个 image 块，alt 严格写成「{payload.visual_hint}」，"
            "且不得设 bleed。图片作为辅助视觉，表格、参数、约束和关键结论须完整呈现在画布；"
            "正文使用简洁完整的表达；speaker_notes 仅作补充，不能承接本页标题承诺的核心内容。"
        )
    if payload.skeleton_hint:
        rules.append(f"本页版式必须按此骨架组织：{payload.skeleton_hint}。")
    if payload.layout_template:
        rules.append(f"本页必须使用已分配模板 {payload.layout_template}；不要改成其他页面的模板。")
    rules.append(
        f"本页叙事职责是 {payload.narrative_role}，证据形态是 {payload.evidence_kind}；"
        "标题应优先写结论，避免只写主题名。"
    )
    if payload.visual_type != "auto":
        visual_rules = {
            "line": "围绕同一指标的时间变化写趋势解读，不要逐点复述全部数值。",
            "pie": "解释占比最高项、最低项和结构偏向，不要写成时间趋势。",
            "bar": "写最高项、最低项和差距，不要把分类比较写成时间趋势。",
            "column": "写分类项之间的高低差异，不要把分类比较写成时间趋势。",
            "flow": "必须输出可编辑 diagram 的 nodes/edges。原文有顺序时允许线性流程；"
            "条件分支、并行汇合、异步任务和循环回退必须保留原文拓扑与条件标签。"
            "并列规则不连成依赖，不得编造分支或把异步后台任务画成前台等待。",
            "timeline": "使用并列卡片网格表达阶段、时间和交付物；禁止纵向串联节点、连接轴和箭头。",
            "financial_table": "使用财务明细表表达同一指标在多个期间的对照，突出最新期间和重点行。",
            "waterfall": "使用起点、增减项和终点表达桥接变化；增减项必须来自 evidence。",
            "combo_chart": "使用柱形表达主指标、折线表达率或辅助指标，两个系列必须保持相同期间。",
        }
        rules.append(
            f"用户指定视觉类型为 {payload.visual_type}，必须按该类型生成内容："
            f"{visual_rules.get(payload.visual_type, '')}"
        )
    if payload.topic_mode:
        rules.append(TOPIC_SCOPE_RULES)
    if not payload.allow_callout:
        rules.append("本页不得出现 callout 强调框，也不得出现来源说明块。")
    else:
        rules.append("本页最多使用一个 variant=note 的强调框；不得出现来源说明块。")
    return "".join(f"\n{index}. {rule}" for index, rule in enumerate(rules, start=8))


def _enterprise_writing_rules(payload: SlideGenerationInput) -> str:
    rules = (
        "内容约束：一页只支撑一个核心观点，保持与 blueprint 的主线一致。"
        "分析页标题表达有证据的判断，封面/目录/定义页可用主题标题。"
        "图表和 KPI 的数字仅使用 evidence 中的值，保留指标、单位、时间和范围。"
        "没有数值证据就使用定性描述；不要编造增长率、负责人、期限或资源承诺。"
        "图表页的解读说明变化与影响，不逐项重复读数；相关性不能表述为因果。"
        "事实、推断、建议、预测须明确区分。行动页缺负责人或日期时注明尚未确定。"
        "正文用短句，cards 不使用装饰性 emoji，图表图例保持可读。"
        "卡片标题简短、解释放 desc；不得用省略号截断任何事实。"
        "已确认或已配置的事项不能改写为待决策；模拟测试不能推导为运行时未启用。"
        "区分历史方案、最终配置和后续局部修复，不合并不同迭代的测试数量或迁移结论。"
        "主标题块 id=title，主体图表 id=chart；"
        "图表只使用已支持的 line/column/bar/pie 类型；财务对照可使用 financial_table、"
        "waterfall 或 combo_chart；简单步骤、阶段清单和推进路径使用 cards、bullets 或 "
        "numbered steps。显式指定 flow 时允许有依据的线性顺序；"
        "其他页面只有分流、判断、并行、异常、审批、驳回、"
        "汇聚等关系才使用 flow diagram。"
        "flow diagram 只连接原文有依据的顺序、分支、判断、并行或汇聚关系；"
        "节点只保留短标题和短描述，不把解释段落塞进节点。"
        "来源 diagrams 是已确认的原始关系，必须保留节点、方向、条件标签与回路；"
        "判断节点 kind=decision，其余 kind=process。表格字段名、标识符和数据不得用省略号截断；"
        "过长表格由服务端续页，不得丢弃行或列。"
        "修复时参考 previous_draft 保留证据和核心结论，优先重排、精简重复措辞，"
        "不要通过添加无依据内容或不断缩小字号满足检查。"
    )
    if payload.topic_mode:
        rules += TOPIC_SCOPE_RULES + (
            "主题正文必须与 other_pages 中每页的目标和要点区分开；"
            "不能只改写标题、卡片名称或句式来制造表面差异。"
        )
    if payload.visual_type == "flow":
        rules += "本页明确指定 flow，输出 diagram；原文顺序允许线性连接，关系仅来自原文。"
    return rules


def _slot_spec(slot: Slot) -> dict:
    capacity = slot.capacity.model_dump(exclude_none=True)
    return {
        "slot_id": slot.id,
        "accepts": list(slot.accepts),
        "required": slot.required,
        "capacity": capacity,
    }
