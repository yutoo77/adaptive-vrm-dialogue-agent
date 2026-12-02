from __future__ import annotations

import asyncio

from app.living_policy import MemoryQuery
from app.longitudinal_memory import MemoryTimeline
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore


class _VerySimilar:
    model = "synthetic-relevance"
    dimensions = 3

    def __init__(self) -> None:
        self.batches: list[tuple[str, ...]] = []

    async def cache_identity(self) -> str:
        return "fixture-only"

    async def embed(self, query: str, documents: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.batches.append(documents)
        return ((1.0, 0.0, 0.0), *((1.0, 0.01, 0.0) for _ in documents))


def test_high_dense_similarity_cannot_override_missing_value_or_name() -> None:
    async def check() -> None:
        store = PersistentMemoryStore.in_memory()
        hours, _ = store.create("琥珀資料館は午前9時に開館する。")
        store.create("白浜資料館で古い地図を見た。")
        store.create("青凪の夕会は18時30分に始まる。", timeline=MemoryTimeline(topic="青凪"))
        provider = _VerySimilar()
        retriever = MemoryRetriever(store, provider)
        for question in (
            "白浜資料館の開館時間は何時？", "紅玉資料館の開館時間は何時？",
            "青凪の夕会は何分間ある？",
        ):
            result = await retriever.retrieve(question)
            assert result.selection == "missing_evidence"
            assert result.considered == result.excluded == 3
            assert not result.hits
        assert not provider.batches  # unwanted approved memory was not even sent to local inference
        helpful = await retriever.retrieve("琥珀資料館は何時に開く？")
        assert [hit.id for hit in helpful.hits] == [hours.id]
        assert provider.batches == [(hours.content,)]

    asyncio.run(check())


def test_topic_alone_does_not_justify_value_taken_from_another_clause() -> None:
    store = PersistentMemoryStore.in_memory()
    store.create("茶浦の看板は寸法だけ決めた。別の展示の椅子は黄色にした。", timeline=MemoryTimeline(topic="茶浦"))
    good, _ = store.create("茶浦の看板は青い木材を使った。", timeline=MemoryTimeline(topic="茶浦"))
    result = asyncio.run(MemoryRetriever(store, _VerySimilar()).retrieve("茶浦の看板は何色だった？"))
    assert [hit.id for hit in result.hits] == [good.id]


def test_grouped_currency_match_and_other_prices_are_not_conflated() -> None:
    store = PersistentMemoryStore.in_memory()
    affordable, _ = store.create("木札を1,900円で買った店は水音工房だった。")
    store.create("栞工房で紙の模型を2,900円で買った。", timeline=MemoryTimeline(topic="栞工房"))
    retriever = MemoryRetriever(store, _VerySimilar())

    async def check() -> None:
        exact = await retriever.retrieve("１，９００円で買った木札について覚えてる？")
        assert [hit.id for hit in exact.hits] == [affordable.id]
        incompatible = await retriever.retrieve("栞工房で1,900円で買った紙の模型について覚えてる？")
        assert not incompatible.hits and incompatible.selection == "missing_evidence"

    asyncio.run(check())


def test_dense_tie_abstains_unless_multiple_records_requested() -> None:
    store = PersistentMemoryStore.in_memory()
    first, _ = store.create("仮設の展示に白い背景を使った。")
    second, _ = store.create("先月の作品に赤い紙を選んだ。")
    retriever = MemoryRetriever(store, _VerySimilar())

    async def check() -> None:
        singular = await retriever.retrieve("象徴的な雰囲気の記憶")
        assert not singular.hits and singular.selection == "ambiguous"
        multi = await retriever.retrieve("象徴的な雰囲気の記憶を両方比べたい")
        assert {hit.id for hit in multi.hits} == {first.id, second.id}

    asyncio.run(check())


def test_world_advice_does_not_attach_owner_facts_but_personal_recall_does() -> None:
    store = PersistentMemoryStore.in_memory()
    memory, _ = store.create("sandbox のアーカイブは右側のメニューから作った。")
    provider = _VerySimilar()
    retriever = MemoryRetriever(store, provider)

    async def check() -> None:
        advice = await retriever.retrieve("新しいアーカイブはどう作ればいい？")
        assert not advice.hits and advice.selection == "general_question"
        assert not provider.batches
        previous = await retriever.retrieve("以前の sandbox アーカイブの作り方は？")
        assert [hit.id for hit in previous.hits] == [memory.id]

    asyncio.run(check())


def test_known_app_scene_scope_is_a_constraint_not_a_relevance_boost() -> None:
    store = PersistentMemoryStore.in_memory()
    learning, _ = store.create("学習の説明には図解があると助かる。", timeline=MemoryTimeline(scope="学習"))
    store.create("雑談の説明には図解を使わない。", timeline=MemoryTimeline(scope="casual"))
    question = "説明の図解について覚えてる？"
    result = asyncio.run(MemoryRetriever(store, _VerySimilar()).retrieve(
        question, plan=MemoryQuery(question, "literal", "learning"),
    ))
    assert [hit.id for hit in result.hits] == [learning.id]


def test_inventory_requires_an_actual_request_not_a_matching_substring() -> None:
    store = PersistentMemoryStore.in_memory()
    store.create("架空の利用者は陶器のカップを使っている。")
    retriever = MemoryRetriever(store)

    async def check() -> None:
        literal = await retriever.retrieve("記憶一覧を見せて")
        assert [hit.reason for hit in literal.hits] == ["direct_recall"]
        quoted = await retriever.retrieve("『記憶一覧』という画面ラベルは自然？")
        assert not quoted.hits

    asyncio.run(check())
