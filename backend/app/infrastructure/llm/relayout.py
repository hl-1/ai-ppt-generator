"""为已有内容块生成备选 layout_tree（换一种排布）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, ValidationError

from app.engine.content.content import Slide
from app.engine.layout.flex_layout import FlexContainer, iter_leaf_block_ids
from app.engine.layout.flex_normalize import normalize
from app.engine.layout.flex_presets import BlockRef, alternate_preset_trees
from app.engine.layout.theme import Theme, get_theme
from app.engine.layout.theme_layout import reflow_slide_to_theme
from app.engine.quality.validation import validate_slide
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.llm.errors import InvalidModelOutputError, InvalidSlideOutputError


class RelayoutTreesDraft(BaseModel):
    trees: list[FlexContainer] = Field(min_length=1, max_length=4)


class DeepSeekRelayoutGenerator:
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

    async def propose(
        self,
        *,
        blocks: list[dict[str, Any]],
        current_tree: FlexContainer | None,
        page_title: str,
        count: int = 2,
    ) -> list[FlexContainer]:
        """向模型要若干备选树；校验失败的丢弃。"""
        refs = [BlockRef(id=str(b["id"]), type=str(b["type"])) for b in blocks]
        block_ids = {ref.id for ref in refs}
        try:
            draft = await self._chat.complete(
                RelayoutTreesDraft,
                system=_system_prompt(),
                user=_user_prompt(
                    blocks=blocks,
                    current_tree=current_tree,
                    page_title=page_title,
                    count=count,
                ),
                purpose="生成备选排布",
            )
        except (InvalidModelOutputError, ValidationError) as error:
            raise InvalidSlideOutputError("模型返回的排布 JSON 不符合约定结构") from error

        accepted: list[FlexContainer] = []
        for tree in draft.trees:
            try:
                normalized = normalize(tree)
                leaves = iter_leaf_block_ids(normalized)
                if set(leaves) != block_ids or len(leaves) != len(block_ids):
                    continue
                accepted.append(normalized)
            except Exception:
                continue
            if len(accepted) >= count:
                break
        return accepted


def build_relayout_candidates(
    *,
    llm_trees: list[FlexContainer],
    blocks: list[dict[str, Any]],
    current_tree: FlexContainer | None,
    limit: int = 3,
    theme: Theme | None = None,
) -> list[tuple[str, FlexContainer]]:
    """合并 LLM 树与预设适配树，去重后截到 limit。"""
    refs = [BlockRef(id=str(b["id"]), type=str(b["type"])) for b in blocks]
    block_ids = {ref.id for ref in refs}
    theme = theme or get_theme("ivory")
    candidates: list[FlexContainer] = []
    seen: set[str] = set()

    def add(tree: FlexContainer) -> None:
        leaves = iter_leaf_block_ids(tree)
        if set(leaves) != block_ids or len(leaves) != len(block_ids):
            return
        candidate = Slide.model_validate(
            {
                "id": "relayout",
                "layout_id": "bullets",
                "layout_mode": "flex",
                "blocks": blocks,
                "layout_tree": tree,
            }
        )
        try:
            candidate = reflow_slide_to_theme(candidate, theme)
        except (ValueError, RuntimeError):
            return
        if any(issue.severity == "error" for issue in validate_slide(candidate, theme=theme)):
            return
        tree = candidate.layout_tree
        sig = json.dumps(tree.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        if sig in seen:
            return
        seen.add(sig)
        candidates.append(tree)

    for tree in llm_trees:
        add(tree)
    for tree in alternate_preset_trees(refs, exclude_tree=current_tree, limit=2):
        add(tree)

    # 当前树也必须通过容量检查，不能为凑数返回会裁切正文的方案。
    if not candidates and current_tree is not None:
        add(normalize(current_tree))

    return [(uuid.uuid4().hex[:10], tree) for tree in candidates[:limit]]


def _system_prompt() -> str:
    return (
        "你是 PPT 灵活排版助手。必须只输出一个 JSON 对象，不要 Markdown。\n"
        '结构：{"trees":[layout_tree, ...]}\n'
        "每个 layout_tree 为 row/column/block 嵌套树，叶子 block_id 必须覆盖给定全部块 id，"
        "且不得引用未知 id。不要改动内容，只重新排布。\n"
        "约束：ratios 取自 {33,38,50,62,67}；深度≤3；row 最多 4 子节点；"
        "给出彼此结构明显不同的方案。"
    )


def _user_prompt(
    *,
    blocks: list[dict[str, Any]],
    current_tree: FlexContainer | None,
    page_title: str,
    count: int,
) -> str:
    body = {
        "page_title": page_title,
        "want": count,
        "blocks": [{"id": b["id"], "type": b["type"]} for b in blocks],
        "current_layout_tree": current_tree.model_dump(mode="json") if current_tree else None,
    }
    return (
        f"请为下列内容块生成 {count} 种不同的 layout_tree。\n{json.dumps(body, ensure_ascii=False)}"
    )
