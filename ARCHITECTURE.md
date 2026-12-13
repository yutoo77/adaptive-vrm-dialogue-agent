# 会話と経験がつながるまで

一緒に見たものを後日思い出すには、「いま見えていること」「以前決めたこと」「誰が何を言ったか」を分けておく必要がある。モデルの返答と、記憶を書き換える権限も分離している。

```mermaid
flowchart TB
  W["Web：入力・共有・声・VRM"] -->|確定した入力| A["FastAPI：認証・セッション・期限"]
  D["Desktop：別の認証と会話"] --> A
  A --> C["文脈の組み立て"]
  C <-->|短期履歴・実際に届いた声かけ| R["RAM / セッション単位"]
  S[("SQLite / 記憶・経験・根拠・版・用途別同意")] -->|利用できる関連項目| C
  C --> M["定型応答 / Ollama / OpenAI"]
  M --> G["配信前と確定前に依存先を再照合"]
  G -->|NDJSON・確定した返答| W
  G --> R
  G -->|確定したターン| L["バックグラウンドで候補化・検証"]
  W -->|提示・再生の受領通知| L
  L --> V["原文・対象・権限・版を再確認"]
  V -->|有効な更新のみ| S
  W <-->|発話権| T["Core 内の期限付き仲裁"]
  D <-->|発話権| T
```

図は主要な依存関係。WebもDesktopもアプリ内のクライアントで、外部サービスへのリクエストは用途ごとに制限する。DesktopはWebの全機能を実行できるわけではない。

## 返答を出す

1. [Webの入口](frontend/src/main.ts) は文字、または端末内で認識した音声を送る。[クライアント](frontend/src/dialogue/DialogueClient.ts) と [FastAPI](backend/app/main.py) が要求を識別し、セッションごとに進行を管理する。
2. [人格](backend/app/character_profile.py) と [文脈](backend/app/context_builder.py) に、その会話の履歴、[記憶検索](backend/app/memory_retrieval.py) で選んだ有効な情報、現在の希望、許可された観測を組み合わせる。語彙検索と任意の端末内Embeddingは候補探しの道具。過去の選択は現在の好みに昇格させない。
3. [Provider](backend/app/providers.py) が生成する。NDJSONは本文を逐次渡し、最後に確定またはエラーを伝える。遅い初回出力、途中の無進捗と[全体の期限](backend/app/dialogue_deadlines.py)を分ける。到達したか不明なPOSTをWebが自動で繰り返さない。
4. [音声列](frontend/src/speech/StreamingSpeechQueue.ts) は文ごとに準備し、再生に合わせて口形・演技を進める。停止と生成取消は別。生成中に採用した記憶などの版の変更を検知すれば残りの配信を打ち切るが、すでに聞こえた部分や外に届いた入力を巻き戻すことはできない。

## 覚える、見直す、忘れる

| 判断 | 意味を解釈する部分 | プログラムが制限する部分 |
| --- | --- | --- |
| 「前からそうだった」か「今変わった」か | [候補・照合](backend/app/semantic_memory.py)。必要なら追加検索後に再構成し、別の推論で検証 | [学習ジョブ](backend/app/semantic_memory_learning.py) と [SQLite](backend/app/persistent_memory.py) が本人の引用、版、有効性、保存直前の変更を確認 |
| 好みかもしれない | [仮説](backend/app/memory_hypothesis.py) に別の経験や反証を対応付ける | 少ない根拠を確定事実として使わない。期限、利用停止、撤回を区別 |
| 「今日は短く」「勉強は例から」 | [明示希望の解釈](backend/app/semantic_adaptation.py) で範囲を分ける | [発言受理時の世代](backend/app/semantic_adaptation_learning.py) と保存時の場面・軸を照合。今の意思を過去の方針より優先 |
| 実際の声や説明への感想 | [経験学習](backend/app/behavior_learning.py) は感想を届いた行動に対応付ける | [根拠の管理](backend/app/behavior_store.py) で重複や反対評価を扱う。再生予定は再生証跡ではない |

同じ希望が記憶と接し方の両方で候補になったとき、発言IDと根拠中の値を照合する。先に一般記憶になった自動の写しは専用の方針へまとめる。取り消し後の遅延処理には、元の発言中の引用範囲を照合できる短期の長さとハッシュを使い、同じ希望を残さないようにする。これは同じ発言を根拠にした重複の防止で、あらゆる言い換えを検出する仕組みではない。

本人が選んだ自動処理と、手動で候補を確認する振り返りは別の入口。外部の意味整理が担当する発言でモデルが保存を見送っても、別の規則で同じ発言を強制保存しない。設定していない場合の[端末内の自動記憶](backend/app/everyday_memory.py)は扱える表現が限られる。学習はモデルの重みの更新ではない。

## 一緒に見る、静かに待つ

- [観測](backend/app/vision.py) と [指示の解決](backend/app/visual_grounding.py) を分ける。[視覚由来の決定](backend/app/visual_decision_learning.py) は端末内の意味判断と、対象・世代・本人発言の検証を組み合わせる。共有中の発言を外部で整理できても、それだけで観測文や画像まで送れるわけではない。
- 後日、[共同体験の想起](backend/app/shared_decision_recall.py) に使うのは有効な保存内容。視覚由来の記録を外部対話で参照する場合は[専用の許可](backend/app/learning_consent.py)も必要。理由だけを直す場合は、判断した日と選択を保持する。理由が未記録なら、条件や提案から補わないよう対話モデルに指示する。保存時も引用を含む本人の文を調べ、質問の断片を理由にしない。
- [声かけの判断](backend/app/proactive_planner.py) と [実行条件](backend/app/living_policy.py) を分ける。待機も正しい判断。実際に届いた言葉だけを次の短い返事につなぎ、表示と発声で二重に数えない。
- [認証](backend/app/core_auth.py) はクライアントの操作範囲を制限する。[発話権](backend/app/core_speech_lease.py) はインスタンス・有効期限を確認し、対応した二つの画面の読み上げを仲裁する。別Coreや未対応クライアントには効かない。

[動かし方](docs/DEMO.md) · [境界と制約](SECURITY.md) · [評価](docs/TECHNICAL_EVALUATION.md)
