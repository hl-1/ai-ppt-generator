"""Search correctness, durable indexing, authorization and real shared-ES contracts."""

import json
import os
import uuid
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.knowledge import search_backend as backend
from app.modules.knowledge.indexing import discover_indexes, execute_knowledge_index
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeSearchIndex
from app.modules.knowledge.tasks import execute_knowledge_import
from tests.test_knowledge import BASE, Queue, space, user


@pytest.fixture
async def client():
    from app.api.deps import get_queue
    from app.main import app

    app.dependency_overrides[get_queue] = lambda: Queue()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


class FakeES:
    def __init__(self):
        self.indexes = {}
        self.documents = {}
        self.fail_bulk = False
        self.down = False
        self.poison = []

    async def handle(self, request):
        if self.down:
            return httpx.Response(503, json={"error": "unavailable"})
        parts = request.url.path.strip("/").split("/")
        index = parts[0]
        if request.method == "HEAD":
            return httpx.Response(200 if index in self.indexes else 404)
        if request.method == "PUT":
            self.indexes[index] = json.loads(request.content)
            return httpx.Response(200, json={"acknowledged": True})
        if parts[-1] == "_mapping":
            return httpx.Response(200, json={index: {"mappings": self.indexes[index]["mappings"]}})
        if index not in self.indexes:
            return httpx.Response(404, json={})
        if parts[-1] == "_bulk":
            lines = request.content.decode().splitlines()
            if self.fail_bulk:
                return httpx.Response(
                    200, json={"errors": True, "items": [{"update": {"status": 429}}]}
                )
            for action, value in zip(lines[::2], lines[1::2], strict=True):
                identifier = json.loads(action)["update"]["_id"]
                fields = json.loads(value)["doc"]
                self.documents.setdefault((index, identifier), {}).update(fields)
            return httpx.Response(
                200,
                json={"errors": False, "items": [{"update": {"status": 200}} for _ in lines[::2]]},
            )
        body = json.loads(request.content)
        if parts[-1] == "_delete_by_query":
            filters = body["query"]["bool"]["filter"]
            for key, document in list(self.documents.items()):
                if key[0] == index and self.allowed(document, filters):
                    del self.documents[key]
            return httpx.Response(200, json={"failures": []})
        filters = body.get("knn", {}).get("filter") or body["query"]["bool"]["filter"]
        documents = [
            (key[1], value)
            for key, value in self.documents.items()
            if key[0] == index and self.allowed(value, filters)
        ]
        if body.get("collapse"):
            distinct = {
                value["content_hash"]: value for _, value in documents if "embedding" in value
            }
            hits = [{"_source": value} for value in distinct.values()]
        elif "knn" in body:
            vector = body["knn"]["query_vector"]
            hits = [
                {"_id": identifier}
                for identifier, value in documents
                if value.get("embedding") == vector
            ]
        else:
            from app.modules.knowledge.retrieval import score

            query = body["query"]["bool"]["must"][0]["multi_match"]["query"]
            hits = [
                {"_id": identifier}
                for identifier, value in documents
                if score(
                    query, value.get("title", "") + value.get("heading", ""), value.get("text", "")
                )
            ]
            hits += [{"_id": identifier} for identifier in self.poison]
        return httpx.Response(
            200, json={"hits": {"hits": hits[: body.get("size", 10)]}, "_shards": {"failed": 0}}
        )

    @staticmethod
    def allowed(document, filters):
        for value in filters:
            if "term" in value and any(
                document.get(key) != expected for key, expected in value["term"].items()
            ):
                return False
            if "terms" in value and any(
                document.get(key) not in expected for key, expected in value["terms"].items()
            ):
                return False
            if "exists" in value and value["exists"]["field"] not in document:
                return False
        return True


@pytest.fixture
def configured(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "knowledge_es_url", "http://es.test")
    monkeypatch.setattr(
        settings,
        "knowledge_es_index_prefix",
        os.environ.get("KNOWLEDGE_ES_INDEX_PREFIX", "aippt_knowledge_test_unit") + "_unit",
    )
    monkeypatch.setattr(settings, "knowledge_embedding_dimensions", 3)
    monkeypatch.setattr(settings, "knowledge_embedding_batch_size", 2)
    monkeypatch.setattr(settings, "embedding_base_url", "https://embeddings.test/v1")
    monkeypatch.setattr(settings, "embedding_model", "test-embedding")
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("test-only"))
    es = FakeES()
    real_client = backend.SearchClient
    monkeypatch.setattr(
        backend,
        "SearchClient",
        lambda current: real_client(current, transport=httpx.MockTransport(es.handle)),
    )
    calls = []

    async def embed(inputs, dimensions, *, query=False):
        calls.extend(inputs)
        return [
            [1.0, 0.0, 0.0] if any(word in text for word in ("成本", "省下来")) else [0.0, 1.0, 0.0]
            for text in inputs
        ]

    monkeypatch.setattr(backend, "embed", embed)
    return es, calls


async def imported(client, text="公司降低成本的措施是合并采购。"):
    headers = await user(client)
    uid = uuid.UUID((await client.get("/api/v1/auth/me", headers=headers)).json()["id"])
    library = await space(client, headers)
    job = (
        await client.post(
            BASE + "/imports",
            headers=headers,
            json={
                "space_id": library,
                "text": text,
                "title": "制度",
                "request_key": str(uuid.uuid4()),
            },
        )
    ).json()
    await execute_knowledge_import({}, job["id"])
    return headers, uid, library, job


async def finish(uid):
    for _ in range(8):
        jobs = await discover_indexes(user_id=uid)
        if not jobs:
            return
        for identifier in jobs:
            await execute_knowledge_index({}, str(identifier))


async def search(client, headers, library, query):
    response = await client.post(
        BASE + "/search", headers=headers, json={"scope": {"space_ids": [library]}, "query": query}
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_semantic_only_match_uses_sql_text_and_scope(client, configured):
    headers, uid, library, job = await imported(client)
    await finish(uid)
    found = await search(client, headers, library, "怎样把钱省下来")
    assert found["retrieval"] == {"backend": "elasticsearch", "mode": "hybrid"}
    assert "合并采购" in found["matches"][0]["text"]
    assert found["matches"][0]["version_id"] == job["version_id"]
    es, _ = configured
    for document in es.documents.values():
        document["text"] = "ES 中的伪造原文"
    verified = await search(client, headers, library, "怎样把钱省下来")
    assert "合并采购" in verified["matches"][0]["text"]


@pytest.mark.asyncio
async def test_es_and_embedding_failures_keep_keyword_search(client, configured, monkeypatch):
    headers, uid, library, _ = await imported(client)
    await finish(uid)

    async def unavailable(*args, **kwargs):
        raise backend.SearchUnavailable("unavailable")

    monkeypatch.setattr(backend, "embed", unavailable)
    degraded = await search(client, headers, library, "合并采购")
    assert degraded["matches"] and degraded["retrieval"]["mode"] == "lexical"
    assert any("语义检索暂不可用" in warning for warning in degraded["warnings"])
    configured[0].down = True
    fallback = await search(client, headers, library, "合并采购")
    assert fallback["matches"] and fallback["retrieval"]["backend"] == "postgresql"
    assert any("回退" in warning for warning in fallback["warnings"])


@pytest.mark.asyncio
async def test_unindexed_content_is_searchable_and_poisoned_ids_do_not_leak(client, configured):
    headers, uid, library, _ = await imported(client)
    pending = await search(client, headers, library, "采购")
    assert pending["matches"]
    await finish(uid)
    other, other_uid, other_library, _ = await imported(client, "绝密客户名单")
    await finish(other_uid)
    async with async_session_factory() as session:
        foreign = await session.scalar(
            select(KnowledgeChunk.id)
            .join(KnowledgeSearchIndex, KnowledgeSearchIndex.parse_id == KnowledgeChunk.parse_id)
            .where(KnowledgeSearchIndex.user_id == other_uid)
        )
    configured[0].poison = [str(foreign)]
    found = await search(client, headers, library, "客户")
    assert all("绝密" not in match["text"] for match in found["matches"])
    assert (
        await client.post(
            BASE + "/search",
            headers=headers,
            json={"scope": {"space_ids": [other_library]}, "query": "客户"},
        )
    ).status_code == 404


@pytest.mark.asyncio
async def test_partial_bulk_failure_retries_without_duplicate_documents(client, configured):
    headers, uid, _, _ = await imported(client)
    es, _ = configured
    es.fail_bulk = True
    jobs = await discover_indexes(user_id=uid)
    await execute_knowledge_index({}, str(jobs[0]))
    state = (await client.get(BASE + "/search/status", headers=headers)).json()
    assert state["states"] == {"failed": 1} and state["lexical_chunks"] == 0
    es.fail_bulk = False
    assert (await client.post(BASE + "/search/reindex", headers=headers)).status_code == 202
    await finish(uid)
    assert len(es.documents) == 1
    assert (await client.get(BASE + "/search/status", headers=headers)).json()["states"] == {
        "ready": 1
    }


@pytest.mark.asyncio
async def test_failed_embedding_keeps_lexical_index_and_can_resume(client, configured, monkeypatch):
    headers, uid, library, _ = await imported(client)
    original = backend.embed

    async def unavailable(*args, **kwargs):
        raise backend.SearchUnavailable("语义服务暂不可用")

    monkeypatch.setattr(backend, "embed", unavailable)
    await finish(uid)
    state = (await client.get(BASE + "/search/status", headers=headers)).json()
    assert state["states"] == {"partial": 1} and state["lexical_chunks"] == 1
    assert (await search(client, headers, library, "采购"))["matches"]
    monkeypatch.setattr(backend, "embed", original)
    await client.post(BASE + "/search/reindex", headers=headers)
    await finish(uid)
    assert (await client.get(BASE + "/search/status", headers=headers)).json()["vector_chunks"] == 1


@pytest.mark.asyncio
async def test_rebuild_reuses_vectors_and_title_refresh_preserves_semantics(client, configured):
    headers, uid, library, job = await imported(client)
    await finish(uid)
    es, calls = configured
    count = len(calls)
    await client.post(BASE + "/search/reindex", headers=headers)
    await finish(uid)
    assert len(calls) == count and len(es.documents) == 1
    await client.patch(
        BASE + f"/items/{job['item_id']}", headers=headers, json={"title": "新采购制度"}
    )
    await finish(uid)
    assert len(calls) == count
    assert (await search(client, headers, library, "新采购制度"))["matches"]


@pytest.mark.asyncio
async def test_deletion_and_membership_revocation_take_effect_before_es_cleanup(client, configured):
    headers, uid, library, job = await imported(client)
    await finish(uid)
    await client.delete(BASE + f"/spaces/{library}/items/{job['item_id']}", headers=headers)
    assert not (await search(client, headers, library, "采购"))["matches"]
    await client.delete(BASE + f"/items/{job['item_id']}", headers=headers)
    await finish(uid)
    assert not configured[0].documents


@pytest.mark.asyncio
async def test_membership_revoked_during_semantic_request_stops_response(
    client, configured, monkeypatch
):
    headers, uid, library, job = await imported(client)
    await finish(uid)
    original = backend.embed

    async def revoke(inputs, dimensions, *, query=False):
        if query:
            await client.delete(BASE + f"/spaces/{library}/items/{job['item_id']}", headers=headers)
        return await original(inputs, dimensions, query=query)

    monkeypatch.setattr(backend, "embed", revoke)
    response = await client.post(
        BASE + "/search",
        headers=headers,
        json={
            "scope": {"space_ids": [library]},
            "query": "怎样把钱省下来",
        },
    )
    assert response.status_code == 409
    assert "matches" not in response.json()


@pytest.mark.asyncio
async def test_missing_index_is_rebuilt_and_model_change_uses_new_generation(
    client, configured, monkeypatch
):
    headers, uid, library, _ = await imported(client)
    await finish(uid)
    es, _ = configured
    original = backend.profile().index
    es.indexes.clear()
    es.documents.clear()
    await finish(uid)
    assert (await search(client, headers, library, "采购"))["matches"]
    monkeypatch.setattr(get_settings(), "embedding_model", "changed-model")
    await finish(uid)
    assert backend.profile().index != original
    assert len(es.indexes) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vectors,inputs",
    [
        ([{"index": 0, "embedding": [1.0, 0.0]}], ["first"]),
        ([{"index": 0, "embedding": [float("nan"), 0.0, 1.0]}], ["first"]),
        ([{"index": 0, "embedding": [0.0, 0.0, 0.0]}], ["first"]),
        (
            [
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
            ],
            ["first", "second"],
        ),
    ],
)
async def test_embeddings_reject_malformed_batches(monkeypatch, vectors, inputs):
    original_client = httpx.AsyncClient

    async def handler(request):
        return httpx.Response(200, content=json.dumps({"data": vectors}))

    monkeypatch.setattr(
        backend,
        "httpx",
        SimpleNamespace(
            AsyncClient=lambda **kwargs: original_client(
                transport=httpx.MockTransport(handler), **kwargs
            ),
            HTTPError=httpx.HTTPError,
        ),
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://embedding.test/v1")
    with pytest.raises(backend.SearchUnavailable):
        await backend.embed(inputs, 3)


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("KNOWLEDGE_ES_LIVE_TEST") != "1",
    reason="Requires isolated namespace in shared Elasticsearch",
)
async def test_shared_es_ik_knn_bulk_and_owner_filters(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://mock-embedding.test/v1")
    monkeypatch.setattr(settings, "embedding_model", "integration-test")
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("test-only"))
    monkeypatch.setattr(settings, "knowledge_embedding_dimensions", 3)
    monkeypatch.setattr(settings, "knowledge_vector_similarity", 0.8)

    async def embed(inputs, dimensions, *, query=False):
        return [
            [1.0, 0.0, 0.0]
            if any(word in value for word in ("省下来", "成本"))
            else [0.0, 1.0, 0.0]
            for value in inputs
        ]

    monkeypatch.setattr(backend, "embed", embed)
    headers, uid, library, _ = await imported(client)
    await finish(uid)
    semantic = await search(client, headers, library, "怎样把钱省下来")
    assert semantic["retrieval"]["mode"] == "hybrid"
    assert "合并采购" in semantic["matches"][0]["text"]
    lexical = await search(client, headers, library, "合并采购")
    assert lexical["matches"]
    other, other_uid, other_library, _ = await imported(client, "客户隐私资料")
    await finish(other_uid)
    assert not (await search(client, other, other_library, "怎样把钱省下来"))["matches"]
    await client.delete(BASE + f"/items/{semantic['matches'][0]['item_id']}", headers=headers)
    await finish(uid)
    async with backend.SearchClient(backend.profile()) as es:
        assert not (await es.lexical(uid, [semantic["matches"][0]["parse_id"]], "采购", 10))[
            "hits"
        ]["hits"]


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.environ.get("KNOWLEDGE_ES_LIVE_TEST") != "1",
    reason="Requires shared ES and an isolated worker",
)
async def test_real_isolated_worker_builds_es_index(client, monkeypatch):
    from arq.connections import RedisSettings, create_pool
    from arq.worker import Worker

    from app.infrastructure.redis.namespace import redis_key
    from app.worker.settings import WorkerSettings

    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_DIMENSIONS", "0")
    monkeypatch.setattr(get_settings(), "knowledge_embedding_dimensions", 0)
    headers, uid, library, _ = await imported(client)
    jobs = await discover_indexes(user_id=uid)
    name = redis_key("knowledge:test:index-worker")
    pool = await create_pool(
        RedisSettings.from_dsn(get_settings().redis_url), default_queue_name=name
    )
    worker = Worker(
        WorkerSettings.functions,
        redis_pool=pool,
        queue_name=name,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        log_results=False,
    )
    try:
        for identifier in jobs:
            await pool.enqueue_job("execute_knowledge_index", str(identifier))
        await worker.async_run()
        progress = (await client.get(BASE + "/search/status", headers=headers)).json()
        assert progress["states"] == {"ready": 1}
        assert progress["lexical_chunks"] == 1
        assert (await search(client, headers, library, "合并采购"))["matches"]
        assert worker.jobs_failed == 0
    finally:
        await worker.close()
        await pool.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,accepted",
    [
        ("queued", True),
        ("partial", True),
        ("failed", True),
        ("deleting", True),
        ("ready", False),
        ("deleted", False),
        ("indexing", False),
    ],
)
async def test_index_worker_dispatch_recognizes_durable_states(monkeypatch, state, accepted):
    from app.worker import isolation

    identifier = uuid.uuid4()
    row = SimpleNamespace(id=identifier, status=state)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, model, key):
            assert model is KnowledgeSearchIndex and key == identifier
            return row

    monkeypatch.setattr(isolation, "async_session_factory", Session)
    resolved = await isolation.identity("execute_knowledge_index", [str(identifier)], "job")
    assert bool(resolved) == accepted
    if accepted:
        assert resolved == (str(identifier), f"knowledge:execute_knowledge_index:{identifier}")
