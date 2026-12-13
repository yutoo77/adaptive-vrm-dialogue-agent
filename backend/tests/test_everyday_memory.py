from datetime import UTC, datetime, timedelta

import pytest

from app.everyday_memory import EverydayMemory
from app.longitudinal_memory import MemoryTimeline
from app.persistent_memory import MemoryRevisionError, PersistentMemoryStore
from app.shared_decision_recall import decision_scope, is_shared_decision, prior_decision_request

JAN3_JST_MIDNIGHT = datetime(2026, 1, 2, 15, tzinfo=UTC)


def test_opt_in_colloquial_owner_fact_and_persistence_without_chat_log(tmp_path):
    database = tmp_path / "memory.sqlite"
    store = PersistentMemoryStore(database)
    learner = EverydayMemory(store)
    assert learner.apply_committed("web", "紅茶が好きなんだ", "a", enabled=False).saved is None
    assert not store.list()
    result = learner.apply_committed("web", "最近 Rust を勉強してる。明日は少し散歩しよう。", "b", enabled=True)
    assert result.action == "created"
    assert result.saved is not None
    assert result.saved.content == "本人はRustを勉強している"
    assert result.saved.timeline.horizon == "ongoing"
    assert result.saved.automatic_evidence is not None
    assert result.saved.automatic_evidence.signals[0].quote == "最近 Rust を勉強してる"
    store.close()
    next_start = PersistentMemoryStore(database)
    assert next_start.active() == (result.saved,)
    assert next_start.active()[0].source == "manual"  # Existing clients still know the source enum.
    next_start.close()


@pytest.mark.parametrize("line", [
    "今日は短めでお願い。紅茶は今だけがいい。",
    "赤が好きかもしれない。",
    "友人は緑が好きだよ。",
    "田中さんは紅茶が好きだよ。",
    "「紅茶が好き」と言った。",
    "もし紅茶が好きならいいね。",
    "普段から紅茶が好き。記憶しないで。",
    "普段から紅茶が好き。今回は保存しないでね。",
    "パスワードの練習を勉強してる。",
    "青が好き？",
])
def test_unconfirmed_other_sensitive_and_temporary_statements_do_not_create_fact(line):
    store = PersistentMemoryStore.in_memory()
    assert EverydayMemory(store).apply_committed("web", line, "a", enabled=True).saved is None
    assert not store.list()


def test_stated_state_change_keeps_period_then_false_past_value_is_corrected_in_place():
    now = JAN3_JST_MIDNIGHT
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    learner = EverydayMemory(store)
    def send(message, turn):
        return learner.apply_committed("web", message, turn, enabled=True)

    blue = send("好きな色は青だよ", "a").saved
    assert blue is not None
    now += timedelta(days=1)
    conflict = send("好きな色は紫だよ", "b")
    assert conflict.saved is None and "上書きしません" in conflict.notice
    green = send("好きな色は前は青だったけど、今は緑だよ", "c").saved
    assert green is not None
    assert store.active() == (green,)
    old = store.get(blue.id)
    assert old is not None and old.timeline.valid_until == now and old.content.endswith("青")
    assert old.revision == blue.revision + 1
    assert len(store.active(include_historical=True)) == 2
    edited = send("好きな色は緑じゃなくて黄だった", "d")
    assert edited.action == "updated"
    assert edited.saved is not None and edited.saved.id == green.id
    assert edited.saved.content.endswith("黄")
    assert edited.saved.timeline.valid_from == now
    assert store.current_versions({green.id: (green.revision, green.content)}) == set()
    assert send("好きな色の記憶を消して", "e").action == "skipped"  # Current and former states share a label.
    assert send("「本人の好きな色は黄」の記憶を消して", "f").action == "deleted"
    assert not store.active()


def test_relative_day_attaches_owner_clock_and_retention():
    now = JAN3_JST_MIDNIGHT + timedelta(minutes=5)
    store = PersistentMemoryStore(":memory:", max_items=2, clock=lambda: now)
    manual = store.create("長く残す手動記憶", timeline=MemoryTimeline(expires_at=now + timedelta(days=3)))[0]
    learner = EverydayMemory(store)
    event = learner.apply_committed("web", "昨日、湖畔の読書会に参加したよ", "a", enabled=True).saved
    assert event is not None
    assert event.content.startswith("2026-01-02")
    assert event.timeline.occurred_at == JAN3_JST_MIDNIGHT - timedelta(days=1)
    assert event.automatic_evidence is not None and event.automatic_evidence.date_precision == "day"
    now += timedelta(days=368)
    learned = learner.apply_committed("web", "紅茶が好きなんだ", "b", enabled=True)
    assert learned.action == "created"
    assert store.get(event.id) is None and store.get(manual.id) is not None


def test_quota_never_evicts_owner_managed_rows_and_sensitive_forget_leaves_no_receipt():
    now = JAN3_JST_MIDNIGHT
    store = PersistentMemoryStore(":memory:", max_items=1, clock=lambda: now)
    pinned = store.create("電話番号は検証用の値", timeline=MemoryTimeline(expires_at=now + timedelta(days=2)))[0]
    now += timedelta(days=3)
    learner = EverydayMemory(store)
    skipped = learner.apply_committed("web", "紅茶が好きなんだ", "a", enabled=True)
    assert skipped.saved is None and "最大" in skipped.notice
    assert store.get(pinned.id) is not None
    forgotten = learner.apply_committed("web", "「電話番号は検証用の値」の記憶を消して", "b", enabled=True)
    assert forgotten.action == "deleted"
    assert not store.list()


def test_ambiguous_old_state_and_disabled_match_are_never_revived():
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    initial = learner.apply_committed("web", "好きな飲み物は紅茶です", "a", enabled=True).saved
    assert initial is not None
    inactive = store.set_enabled(initial.id, False, expected_revision=initial.revision)
    assert inactive is not None and not inactive.enabled
    duplicate = learner.apply_committed("desk", "好きな飲み物は紅茶です", "b", enabled=True)
    assert duplicate.saved is None
    assert store.list() == (inactive,)


def test_three_turns_create_grounded_joint_choice_and_next_day_recall_scope():
    now = JAN3_JST_MIDNIGHT
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    learner = EverydayMemory(store)
    for message, turn in [("ランプの配置は右のランプがいいな", "a"), ("机が暗いから", "b")]:
        assert learner.apply_committed("web", message, turn, enabled=True, visual_target_id="target-one").saved is None
    assert not store.active()
    result = learner.apply_committed("web", "じゃあこれにする", "c", enabled=True, visual_target_id="target-one")
    assert result.saved is not None
    assert is_shared_decision(result.saved)
    assert result.saved.timeline.topic == "ランプの配置"
    assert "右のランプ" in result.saved.content and "机が暗い" in result.saved.content
    assert "target-one" not in result.saved.content
    assert result.saved.automatic_evidence is not None
    assert [item.request_id for item in result.saved.automatic_evidence.signals] == ["a", "b", "c"]
    now += timedelta(days=1)
    query = "昨日一緒に選んだものの理由を教えて"
    assert prior_decision_request(query)
    scope = decision_scope(query, (), None, now)
    assert scope is not None and scope.matches(result.saved)


@pytest.mark.parametrize("intervening,target", [
    ("このまま続けよう", "target-two"),
    ("ところで別の話", "target-one"),
    ("このまま続けよう", None),
    ("やっぱり左", "target-one"),
])
def test_old_reason_never_moves_to_a_new_share_or_changed_proposal(intervening, target):
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    learner.apply_committed("web", "右のランプがいいな", "a", enabled=True, visual_target_id="target-one")
    learner.apply_committed("web", "机が暗いから", "b", enabled=True, visual_target_id="target-one")
    learner.apply_committed("web", intervening, "c", enabled=True, visual_target_id=target)
    result = learner.apply_committed("web", "じゃあこれにする", "d", enabled=True, visual_target_id=target)
    assert result.saved is None
    assert not store.list()


def test_late_reason_requires_current_confirmed_user_choice_not_assistant_text():
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    pending = learner.apply_committed("web", "右に決めた", "a", enabled=True, visual_target_id="visual")
    assert pending.saved is None
    other_session = learner.apply_committed("desk", "理由は見やすいから", "b", enabled=True, visual_target_id="visual")
    assert other_session.saved is None
    result = learner.apply_committed("web", "理由は机に光が届くから", "c", enabled=True, visual_target_id="visual")
    assert result.saved is not None and "机に光が届く" in result.saved.content
    learner.apply_committed("web", "右に決めた", "d", enabled=True, visual_target_id="visual")
    learner.apply_committed("web", "うん", "e", enabled=False, visual_target_id="visual")
    late = learner.apply_committed("web", "理由は明るいから", "f", enabled=True, visual_target_id="visual")
    assert late.saved is None


def test_joint_choice_correction_does_not_keep_wrong_choice_or_invent_a_reason():
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    original = learner.apply_committed(
        "web", "ランプの配置は右のランプに決めた。理由は机が暗いから", "a", enabled=True, visual_target_id="still",
    ).saved
    assert original is not None
    edited = learner.apply_committed(
        "web", "ランプの配置は右のランプじゃなくて左のランプだった。理由は本が読みやすいから", "b",
        enabled=True,
    ).saved
    assert edited is not None and edited.id == original.id and edited.revision > original.revision
    assert edited.timeline == original.timeline
    assert "本が読みやすい" in edited.content and "右" not in edited.content and "机が暗い" not in edited.content


def test_another_session_can_correct_just_the_explicitly_dated_choice_reason():
    now = JAN3_JST_MIDNIGHT
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    learner = EverydayMemory(store)
    content = (
        "一緒に決めたこと：灯台札。 選んだもの：灰色紙。 "
        "本人が確認した理由：色の明るさ。 比較した候補：白い紙／灰色紙。 本人が確認した条件：夕方の展示"
    )
    timeline = MemoryTimeline(horizon="episode", topic="灯台札", attribute="shared_decision",
                              occurred_at=now - timedelta(days=1))
    original, _ = store.create(content, kind="episodic", facet="detail", timeline=timeline)
    newer, _ = store.create(content.replace("選んだもの：灰色紙", "選んだもの：白い紙"),
                            kind="episodic", facet="detail", timeline=timeline.model_copy(update={"occurred_at": now}))
    assert learner.apply_committed(
        "next-session", "前に決めた灯台札の決め手は色の明るさじゃなくて、上から読みやすかったから。",
        "first", enabled=True,
    ).saved is None  # Two otherwise matching dates: never guess which episode.
    response = learner.apply_committed(
        "next-session", "昨日決めた灯台札の決め手は色の明るさじゃなくて、上から読みやすかったからだよ。", "second",
        enabled=True,
    )
    corrected = response.saved
    assert response.action == "updated" and response.withhold_learning
    assert corrected.id == original.id and corrected.revision == original.revision + 1
    assert corrected.timeline == original.timeline and store.get(newer.id) == newer
    assert "理由：上から読みやすかった" in corrected.content and "色の明るさ" not in corrected.content
    assert "選んだもの：灰色紙" in corrected.content and "夕方の展示" in corrected.content
    assert corrected.automatic_evidence.origin == "owner_correction"
    assert corrected.automatic_evidence.decision_provenance is None


def test_reason_correction_never_uses_partial_topic_or_disabled_snapshot():
    now = JAN3_JST_MIDNIGHT
    store = PersistentMemoryStore(":memory:", clock=lambda: now)
    row, _ = store.create(
        "一緒に決めたこと：灯台札。 選んだもの：灰色紙。 本人が確認した理由：色の明るさ",
        kind="episodic", facet="detail",
        timeline=MemoryTimeline(horizon="episode", topic="灯台札", attribute="shared_decision",
                                occurred_at=now - timedelta(days=1)),
    )
    learner = EverydayMemory(store)
    mismatch = learner.apply_committed(
        "web", "昨日選んだ小灯台札の理由だけ訂正：上から読みやすかったから。", "wrong", enabled=True,
    )
    assert mismatch.saved is None and mismatch.withhold_learning and store.get(row.id) == row
    rejected = learner.apply_committed(
        "web", "昨日選んだ灯台札の理由は手触りじゃなくて、上から読みやすかったから。", "wrong-old", enabled=True,
    )
    assert rejected.saved is None and store.get(row.id) == row
    stopped = store.set_enabled(row.id, False, expected_revision=row.revision)
    withheld = learner.apply_committed(
        "web", "昨日選んだ灯台札の理由だけ訂正：上から読みやすかったから。", "disabled", enabled=True,
    )
    assert withheld.saved is None and withheld.withhold_learning and store.get(row.id) == stopped


@pytest.mark.parametrize("commitment", ["じゃあこっちに決めたよ。", "右のやつにしよう。"])
def test_local_focused_deictic_choice_uses_only_authored_names_and_reason(commitment):
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    def learn(text, request_id):
        return learner.apply_committed(
            "web", text, request_id, enabled=True, visual_target_id="same-observation", visual_focus="right",
            allow_new_decision=False,  # External semantic lane allowed elsewhere; this path is local disambiguation.
        )
    assert learn("ランプの台、左は群青の厚紙、右は竹の板", "options").saved is None
    assert learn(commitment, "decision").saved is None
    outcome = learn("倒れにくいから。", "reason")
    row = outcome.saved
    assert row is not None and outcome.withhold_learning and is_shared_decision(row)
    assert "選んだもの：竹の板" in row.content and "理由：倒れにくい" in row.content
    assert "群青" not in row.content and "same-observation" not in row.automatic_evidence.model_dump_json()
    assert [item.request_id for item in row.automatic_evidence.signals] == ["options", "reason", "decision"]
    assert row.automatic_evidence.decision_provenance == "consented_shared_owner_text"
    updated = learner.apply_committed(
        "other", "今日選んだランプの台の理由は倒れにくいじゃなくて、光を通すから。", "repair",
        enabled=True,
    ).saved
    assert updated is not None and updated.timeline == row.timeline
    assert updated.automatic_evidence.decision_provenance == "consented_shared_owner_text"


def test_directional_choice_never_licenses_a_different_active_focus():
    learner = EverydayMemory(PersistentMemoryStore.in_memory())
    args = {"enabled": True, "visual_target_id": "still", "visual_focus": "right", "allow_new_decision": False}
    learner.apply_committed("web", "灯台札、左は銀の厚紙、右は若竹の木札", "a", **args)
    assert learner.apply_committed("web", "左のほうにしよう。軽いから。", "b", **args).saved is None


@pytest.mark.parametrize(("mapping", "target", "focus", "revoke"), [
    ("ランプの台、左は群青の厚紙、右は竹の板", "changed", "right", False),
    ("ランプの台、左は群青の厚紙、右は竹の板", "same", "left", False),
    ("ランプの台、左は群青の厚紙、右は竹の板", "same", None, False),
    ("ランプの台、左は群青の厚紙、右は竹の板", "same", "right", True),
    ("ランプの台、左は群青の厚紙、右は竹の板、右は麻の板", "same", "right", False),
    ("ランプの台、左は群青の厚紙、右は群青の厚紙", "same", "right", False),
    ("ランプの台、左はこれ、右はそれ", "same", "right", False),
])
def test_local_focused_choice_requires_current_scope_and_clear_owner_names(mapping, target, focus, revoke):
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    learner.apply_committed(
        "web", mapping, "options", enabled=True, visual_target_id="same", visual_focus="right",
        allow_new_decision=False,
    )
    if revoke:
        learner.reset_scope("web", "same")
    response = learner.apply_committed(
        "web", "これにする。倒れにくいから。", "commit", enabled=True, visual_target_id=target, visual_focus=focus,
        allow_new_decision=False,
    )
    assert response.saved is None and not store.list()


@pytest.mark.parametrize("condition", [False, True])
def test_local_shared_choice_correction_does_not_discard_structured_conditions(condition):
    store = PersistentMemoryStore.in_memory()
    learner = EverydayMemory(store)
    content = (
        "一緒に決めたこと：ランプの配置。 選んだもの：右のランプ。 "
        "本人が確認した理由：机が暗い。 比較した候補：右のランプ／左のランプ"
    )
    if condition:
        content += "。 本人が確認した条件：机が空いている"
    original, _ = store.create(
        content, kind="episodic", facet="detail",
        timeline=MemoryTimeline(horizon="episode", topic="ランプの配置", attribute="shared_decision",
                                occurred_at=store.clock_now()),
    )
    response = learner.apply_committed(
        "web", "ランプの配置は右のランプじゃなくて左のランプだった。理由は本が読みやすいから", "b",
        enabled=True,
    )
    if condition:
        assert response.withhold_learning and response.saved is None and store.get(original.id) == original
    else:
        assert response.saved is not None and response.saved.timeline == original.timeline
        assert "比較した候補：右のランプ／左のランプ" in response.saved.content


def test_automatic_cas_does_not_overwrite_a_newer_manual_edit():
    store = PersistentMemoryStore.in_memory()
    initial = EverydayMemory(store).apply_committed("web", "好きな色は青", "a", enabled=True).saved
    assert initial is not None and initial.automatic_evidence is not None
    manual = store.update(initial.id, "本人の好きな色は橙", expected_revision=initial.revision)
    assert manual is not None and manual.automatic_evidence is None
    with pytest.raises(MemoryRevisionError):
        store.save_automatic(
            "本人の好きな色は赤", initial.automatic_evidence, kind=initial.kind, facet=initial.facet,
            timeline=initial.timeline, predecessor=initial, transition="correct",
        )
    assert store.get(initial.id) == manual
