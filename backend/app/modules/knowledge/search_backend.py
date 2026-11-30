"""Project-owned ES indexes; every query includes owner and authorized parse IDs."""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.core.config import get_settings


class SearchUnavailable(Exception):
    pass


@dataclass(frozen=True)
class SearchProfile:
    index: str
    generation: str
    dimensions: int

    @property
    def semantic(self):
        return self.dimensions > 0


def profile():
    settings = get_settings()
    if not settings.knowledge_es_url:
        return None
    parsed = urlsplit(settings.knowledge_es_url)
    prefix = settings.knowledge_es_index_prefix
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"aippt_knowledge[a-z0-9_-]{0,70}", prefix)
    ):
        raise SearchUnavailable("搜索服务配置无效")
    dimensions = (
        settings.knowledge_embedding_dimensions
        if settings.embedding_model
        and settings.embedding_base_url
        and settings.embedding_api_key.get_secret_value()
        else 0
    )
    signature = hashlib.sha256(
        json.dumps(
            [
                "ik-rrf-qwen-query-v1",
                settings.embedding_base_url,
                settings.embedding_model,
                dimensions,
            ]
        ).encode()
    ).hexdigest()[:16]
    return SearchProfile(f"{prefix}_v1_{signature}", signature, dimensions)


def text_identity(heading, text):
    value = (heading + "\n" + text).strip()
    return value, hashlib.sha256(value.encode()).hexdigest()


async def embed(inputs, dimensions, *, query=False):
    settings = get_settings()
    if query and "qwen" in settings.embedding_model.lower():
        inputs = [
            "Instruct: 根据问题检索能够回答问题的相关资料。\nQuery: " + value for value in inputs
        ]
    try:
        async with httpx.AsyncClient(
            timeout=settings.knowledge_embedding_timeout_seconds, trust_env=False
        ) as client:
            response = await client.post(
                settings.embedding_base_url.rstrip("/") + "/embeddings",
                headers={
                    "Authorization": "Bearer " + settings.embedding_api_key.get_secret_value()
                },
                json={
                    "model": settings.embedding_model,
                    "input": inputs,
                    "encoding_format": "float",
                },
            )
            response.raise_for_status()
            data = response.json()["data"]
        if len(data) != len(inputs) or {v["index"] for v in data} != set(range(len(inputs))):
            raise ValueError("Invalid embedding batch")
        vectors = [value["embedding"] for value in sorted(data, key=lambda v: v["index"])]
        for vector in vectors:
            if (
                len(vector) != dimensions
                or not all(type(value) in (int, float) and math.isfinite(value) for value in vector)
                or not any(vector)
            ):
                raise ValueError("Invalid embedding dimensions or values")
        return vectors
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        raise SearchUnavailable("语义服务暂不可用或向量维度与配置不符") from error


class SearchClient:
    def __init__(self, current, *, transport=None):
        self.profile = current
        settings = get_settings()
        self.prefix = settings.knowledge_es_index_prefix
        headers = {}
        if settings.knowledge_es_api_key.get_secret_value():
            headers["Authorization"] = "ApiKey " + settings.knowledge_es_api_key.get_secret_value()
        auth = (
            (settings.knowledge_es_username, settings.knowledge_es_password.get_secret_value())
            if settings.knowledge_es_username and not headers
            else None
        )
        self.client = httpx.AsyncClient(
            base_url=settings.knowledge_es_url.rstrip("/"),
            headers=headers,
            auth=auth,
            timeout=settings.knowledge_es_timeout_seconds,
            trust_env=False,
            **({"transport": transport} if transport is not None else {}),
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    def checked_index(self, index=None):
        name = index or self.profile.index
        if not re.fullmatch(re.escape(self.prefix) + r"_v1_[a-f0-9]{16}", name):
            raise SearchUnavailable("拒绝访问项目索引范围之外的资源")
        return name

    async def request(self, method, path, **kwargs):
        try:
            response = await self.client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SearchUnavailable("全文搜索服务暂不可用") from error

    async def ensure_index(self):
        index = self.checked_index()
        try:
            response = await self.client.head("/" + index)
            if response.status_code != 404:
                response.raise_for_status()
                mapping = await self.request("GET", f"/{index}/_mapping")
                if (
                    mapping[index]["mappings"].get("_meta", {}).get("generation")
                    != self.profile.generation
                ):
                    raise SearchUnavailable("搜索索引映射与当前配置不符")
                return False
            properties = {
                name: {"type": "keyword"}
                for name in ("user_id", "parse_id", "item_id", "version_id", "content_hash")
            }
            properties.update(
                {
                    name: {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"}
                    for name in ("title", "heading", "text")
                }
            )
            if self.profile.semantic:
                properties["embedding"] = {
                    "type": "dense_vector",
                    "dims": self.profile.dimensions,
                    "index": True,
                    "similarity": "cosine",
                    "index_options": {"type": "int8_hnsw"},
                }
            body = {
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": "strict",
                    "_meta": {"generation": self.profile.generation},
                    "properties": properties,
                },
            }
            # Concurrent workers can both observe 404; only the actual creator resets progress.
            response = await self.client.put("/" + index, json=body)
            if (
                response.status_code == 400
                and response.json().get("error", {}).get("type")
                == "resource_already_exists_exception"
            ):
                return False
            response.raise_for_status()
            return True
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise SearchUnavailable("无法创建或校验项目搜索索引") from error

    async def bulk(self, documents):
        index = self.checked_index()
        lines = []
        for identifier, fields in documents:
            lines.extend(
                (
                    json.dumps({"update": {"_index": index, "_id": str(identifier)}}),
                    json.dumps({"doc": fields, "doc_as_upsert": True}, ensure_ascii=False),
                )
            )
        if not lines:
            return
        body = await self.request(
            "POST",
            f"/{index}/_bulk?refresh=wait_for",
            content="\n".join(lines) + "\n",
            headers={"Content-Type": "application/x-ndjson"},
        )
        if body.get("errors") or len(body.get("items", [])) != len(documents):
            raise SearchUnavailable("部分搜索片段写入失败，后台将重试")

    async def cached_vectors(self, user_id, hashes):
        body = await self.request(
            "POST",
            f"/{self.checked_index()}/_search",
            json={
                "size": len(hashes),
                "_source": ["content_hash", "embedding"],
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"user_id": str(user_id)}},
                            {"terms": {"content_hash": hashes}},
                            {"exists": {"field": "embedding"}},
                        ]
                    }
                },
                "collapse": {"field": "content_hash"},
            },
        )
        return {
            hit["_source"]["content_hash"]: hit["_source"]["embedding"]
            for hit in body["hits"]["hits"]
        }

    async def delete_parse(self, user_id, parse_id, index=None):
        name = self.checked_index(index)
        try:
            response = await self.client.post(
                f"/{name}/_delete_by_query?refresh=true",
                json={
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {"user_id": str(user_id)}},
                                {"term": {"parse_id": str(parse_id)}},
                            ]
                        }
                    },
                    "conflicts": "proceed",
                },
            )
            if response.status_code == 404:
                return
            response.raise_for_status()
            if response.json().get("failures") or response.json().get("timed_out"):
                raise SearchUnavailable("搜索片段清理未完成，后台将重试")
        except (httpx.HTTPError, ValueError) as error:
            raise SearchUnavailable("搜索片段清理暂未完成") from error

    async def lexical(self, user_id, parse_ids, query, limit):
        return await self.request(
            "POST",
            f"/{self.checked_index()}/_search",
            json={
                "size": limit,
                "_source": False,
                "query": {
                    "bool": {
                        "filter": self.filters(user_id, parse_ids),
                        "must": [
                            {
                                "multi_match": {
                                    "query": query,
                                    "fields": ["title^4", "heading^2", "text"],
                                    "type": "best_fields",
                                },
                            }
                        ],
                    }
                },
            },
        )

    @staticmethod
    def filters(user_id, parse_ids):
        return [
            {"term": {"user_id": str(user_id)}},
            {"terms": {"parse_id": [str(i) for i in parse_ids]}},
        ]

    async def vector(self, user_id, parse_ids, vector, limit):
        return await self.request(
            "POST",
            f"/{self.checked_index()}/_search",
            json={
                "size": limit,
                "_source": False,
                "knn": {
                    "field": "embedding",
                    "query_vector": vector,
                    "k": limit,
                    "num_candidates": min(1000, limit * 4),
                    "similarity": get_settings().knowledge_vector_similarity,
                    "filter": self.filters(user_id, parse_ids),
                },
            },
        )


def fuse(rankings):
    weights = {}
    for ranking in rankings:
        for position, identifier in enumerate(dict.fromkeys(ranking), 1):
            weights[identifier] = weights.get(identifier, 0.0) + 1 / (60 + position)
    return weights
