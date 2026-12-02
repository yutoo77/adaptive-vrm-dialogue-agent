from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from app.memory_candidates import propose_memory
from app.memory_retrieval import MemoryRetriever, OllamaEmbeddingProvider
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore


class _Embeddings:
    model = "synthetic-test"
    dimensions = 3
    digest = "one"

    def __init__(self) -> None:
        self.batches: list[tuple[str, ...]] = []

    async def cache_identity(self) -> str:
        return self.digest

    async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.batches.append(documents)
        inputs = (query, *documents)
        return tuple((1.0, 0.0, 0.0) if any(word in text for word in ("音楽", "BGM")) else (0.0, 1.0, 0.0)
                     for text in inputs)


def test_legacy_sqlite_migration_preserves_records(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, content TEXT NOT NULL, normalized_content TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL CHECK(source IN ('manual', 'explicit')),
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_used_at TEXT,
                use_count INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO memories VALUES ('old', '青い鳥が好き', '青い鳥が好き', 'explicit', 'created',
                'updated', 'used', 13);
        """)
    for _ in range(2):
        store = PersistentMemoryStore(path)
        old = store.get("old")
        assert old is not None
        assert (old.content, old.source, old.created_at, old.updated_at, old.use_count) == (
            "青い鳥が好き", "explicit", "created", "updated", 13,
        )
        assert (old.kind, old.facet, old.enabled, old.revision) == ("semantic", "general", True, 1)
        store.close()


def test_candidate_is_exact_ephemeral_and_possible_conflict_is_reviewable() -> None:
    store = PersistentMemoryStore.in_memory()
    old, _ = store.create("以前は機械設計を目標にしていました", facet="goal")
    candidate = propose_memory("こんにちは。私は船舶設計を目指しています。", store)
    assert candidate is not None
    assert (candidate.content, candidate.kind, candidate.facet) == ("私は船舶設計を目指しています", "semantic", "goal")
    assert [(match.id, match.revision, match.reason) for match in candidate.matches] == [
        (old.id, old.revision, "same_facet"),
    ]
    assert store.count() == 1
    replacement = store.update(old.id, candidate.content, expected_revision=old.revision)
    assert replacement is not None
    duplicate = propose_memory(candidate.content, store)
    assert duplicate is not None
    assert duplicate.matches[0].reason == "duplicate"
    with pytest.raises(MemoryRevisionError):
        store.update(old.id, "古い画面から誤って置き換える", expected_revision=old.revision)
    assert store.get(old.id) == replacement


@pytest.mark.parametrize("message", [
    "今日は雨でした",
    "もし私は船舶設計を目指していますと言ったら？",
    "「私は船舶設計を目指しています」",
    "私は今日だけ船舶設計を目指しています。",
    "私はパスワードを勉強しています。",
    "覚えて：私は船舶設計を目指しています。",
])
def test_candidate_rejects_unqualified_or_explicit_sentences(message: str) -> None:
    assert propose_memory(message, PersistentMemoryStore.in_memory()) is None


def test_dense_paraphrase_and_cache_edit_disable_delete_and_model_rotation() -> None:
    async def scenario() -> None:
        store = PersistentMemoryStore.in_memory()
        memory, _ = store.create("静かなBGMを好む")
        embedding = _Embeddings()
        retriever = MemoryRetriever(store, embedding)
        query = "作業中に流す音楽の好みは？"
        assert not (await retriever.retrieve(query, strategy="lexical")).hits
        first = await retriever.retrieve(query)
        assert [(hit.id, hit.reason) for hit in first.hits] == [(memory.id, "semantic")]
        assert first.mode == "hybrid"
        assert first.snippets[0].content == "静かなBGMを好む"
        await retriever.retrieve(query)
        assert embedding.batches == [("静かなBGMを好む",), ()]
        assert set(store.read_embedding_cache("one", 3)) == {memory.id}
        embedding.digest = "two"
        await retriever.retrieve(query)
        assert embedding.batches[-1] == ("静かなBGMを好む",)
        assert not store.read_embedding_cache("one", 3)

        edited = store.update(memory.id, "静かな音楽を好む", expected_revision=memory.revision)
        assert edited is not None
        assert not store.read_embedding_cache("two", 3)
        assert not retriever.revalidate(first).hits
        await retriever.retrieve(query)
        assert embedding.batches[-1] == ("静かな音楽を好む",)
        store.set_enabled(memory.id, False, expected_revision=edited.revision)
        assert not (await retriever.retrieve(query)).hits
        assert not store.read_embedding_cache("two", 3)
        store.set_enabled(memory.id, True)
        await retriever.retrieve(query)
        assert store.delete(memory.id)
        assert not store.read_embedding_cache("two", 3)
        assert not (await retriever.retrieve(query)).hits

    asyncio.run(scenario())


def test_dense_retrieval_discards_a_row_edited_during_embedding() -> None:
    async def scenario() -> None:
        store = PersistentMemoryStore.in_memory()
        row, _ = store.create("静かなBGMを好む")
        entered = asyncio.Event()
        release = asyncio.Event()

        class Slow(_Embeddings):
            async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
                entered.set()
                await release.wait()
                return await super().embed(query, documents)

        retriever = MemoryRetriever(store, Slow())
        task = asyncio.create_task(retriever.retrieve("好きな音楽の雰囲気は？"))
        await asyncio.wait_for(entered.wait(), timeout=1)
        store.update(row.id, "別の好み")
        release.set()
        result = await asyncio.wait_for(task, timeout=1)
        assert not result.hits
        assert not result.snippets
        assert not store.read_embedding_cache("one", 3)

    asyncio.run(scenario())


def test_vector_space_change_during_embedding_does_not_write_cache() -> None:
    async def scenario() -> None:
        store = PersistentMemoryStore.in_memory()
        store.create("静かなBGMを好む")

        class Replaced(_Embeddings):
            async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
                self.digest = "new"
                return await super().embed(query, documents)

        result = await MemoryRetriever(store, Replaced()).retrieve("音楽の好みは？")
        assert result.fallback == "embedding_unavailable"
        assert not store.read_embedding_cache("new", 3)
        assert not store.read_embedding_cache("one", 3)

    asyncio.run(scenario())


def test_transitional_db_edit_without_revision_change_invalidates_snapshot(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "shared.sqlite3"
        store = PersistentMemoryStore(path)
        row, _ = store.create("以前は猫が好き")
        retriever = MemoryRetriever(store)
        result = await retriever.retrieve("以前は猫が好き？")
        assert result.hits
        # An older application version knew neither revision nor the vector table.
        with sqlite3.connect(path) as connection:
            connection.execute("UPDATE memories SET content = ? WHERE id = ?", ("現在は犬が好き", row.id))
        assert not retriever.revalidate(result).hits
        store.write_embedding_cache("old", 3, [(row, b"x" * 12)])
        assert not store.read_embedding_cache("old", 3)
        store.close()

    asyncio.run(scenario())


def test_bad_model_shape_and_timeout_fall_back_without_swallowing_stop() -> None:
    async def scenario() -> None:
        store = PersistentMemoryStore.in_memory()
        row, _ = store.create("無糖の麦茶")

        class Corrupt(_Embeddings):
            async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
                return ((float("nan"),) * 3,) * (1 + len(documents))

        retriever = MemoryRetriever(store, Corrupt())
        result = await retriever.retrieve("無糖の麦茶は？")
        assert result.mode == "lexical" and result.fallback == "embedding_unavailable"
        assert result.hits[0].id == row.id
        assert not store.read_embedding_cache("one", 3)

        class Slow(_Embeddings):
            async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
                await asyncio.sleep(1)
                return await super().embed(query, documents)

        timed = MemoryRetriever(store, Slow(), timeout_seconds=0.01)
        assert (await timed.retrieve("無糖の麦茶は？")).fallback == "embedding_timeout"
        task = asyncio.create_task(MemoryRetriever(store, Slow()).retrieve("無糖の麦茶は？"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_lexical_abstention_and_exact_quantities() -> None:
    async def scenario() -> None:
        store = PersistentMemoryStore.in_memory()
        right, _ = store.create("月舟展示会に紙飛行機を12個飾った", kind="episodic")
        store.create("火星展示会に紙飛行機を120個飾った", kind="episodic")
        retriever = MemoryRetriever(store)
        assert [hit.id for hit in (await retriever.retrieve("紙飛行機を１２個飾った展示会は？")).hits] == [right.id]
        assert not (await retriever.retrieve("スマホの電池を交換する方法は？")).hits

        books, _ = store.create("桜の写真集を11冊、読書会に持っていった", kind="episodic")
        assert not (await retriever.retrieve("桜の写真集を18冊持参した読書会は？")).hits
        same_quantity = await retriever.retrieve("桜の写真集を１１．０冊持っていった読書会は？")
        assert same_quantity.hits[0].id == books.id

    asyncio.run(scenario())


@pytest.mark.parametrize("kwargs", [
    {"base_url": "https://example.invalid"},
    {"base_url": "http://user@localhost:11434"},
    {"base_url": "http://127.0.0.1:11434/not-ollama"},
    {"model": "some-model:cloud"},
])
def test_ollama_routes_only_to_local_model(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        OllamaEmbeddingProvider(**kwargs)
