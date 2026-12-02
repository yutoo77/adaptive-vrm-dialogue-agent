import asyncio
from datetime import UTC, datetime

from app.context_builder import build_context
from app.conversation import DialogueContext
from app.longitudinal_memory import MemoryTimeline
from app.memory_retrieval import MemoryRetriever
from app.persistent_memory import PersistentMemoryStore
from app.providers import OpenAIProvider


def test_temporal_and_scene_provenance_is_dispatched_as_budgeted_data_only():
    store = PersistentMemoryStore.in_memory()
    try:
        memory, _ = store.create(
            "星図展示では、用意した短い説明を選んだ。", kind="episodic",
            timeline=MemoryTimeline(
                horizon="episode", topic="星図展示", scope="<not-an-instruction>",
                occurred_at=datetime(2026, 11, 8, hour=3, tzinfo=UTC),
            ),
        )
        message = "前の星図展示で選んだ短い説明を思い出して。"
        matches = asyncio.run(MemoryRetriever(store).retrieve(message))
        assert [hit.id for hit in matches.hits] == [memory.id]
        snapshot = DialogueContext(recent_messages=(), relevant_memories=matches.snippets)
        context = build_context(snapshot, message, "balanced", adapt=True)
        model_items = OpenAIProvider._input_items(message, context)
        assert model_items[0]["role"] == "user"
        assert 'occurred_at="2026-11-08T03:00:00+00:00"' in model_items[0]["content"]
        assert f'recorded_at="{memory.created_at}"' in model_items[0]["content"]
        assert 'horizon="episode"' in model_items[0]["content"]
        assert 'scope="&lt;not-an-instruction&gt;"' in model_items[0]["content"]
        assert model_items[-1]["content"] == message
        assert context.input_chars >= len(matches.snippets[0].prompt_text())
        tight = build_context(
            snapshot, message, "balanced", adapt=True, max_context_chars=len(message) + len(memory.content),
        )
        assert tight.relevant_memories == ()
    finally:
        store.close()
