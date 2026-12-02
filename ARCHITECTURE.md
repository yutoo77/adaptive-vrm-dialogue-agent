# 構成と設計判断

一人のしずくを、向き合って話すWebと、日常に置くDesktopで使う。二つのアプリに記憶を複製せず、同じPCで稼働するFastAPIを正本にします。見え方と再生の責任は各クライアントに残し、Webだけ・定型応答だけでも起動できる構成です。

```mermaid
flowchart LR
    subgraph PC[同じ PC]
        Web[Adaptive Web<br/>文字・録音・画像・VRM] -->|Vite が Web 認証を付与| Core[FastAPI Core<br/>人格・対話・検索・発話権]
        Desktop[Shizuku Desktop<br/>会話・控えめな描画・Quiet] -->|Electron メインに Desktop 認証| Core
        Core -->|本文・確定した演技／声の指示| Web
        Core -->|本文・確定した演技／声の指示| Desktop
        Core <--> Retain[(SQLite<br/>承認した記憶・方針・根拠)]
        Core <--> Volatile[RAM<br/>各セッションの短期文脈・一時候補]
        Core --> Local[任意の Ollama・faster-whisper]
        Core --> Voice[ローカル VOICEVOX]
        Desktop -->|確定した本文だけを合成| Voice
    end
    Core -. 設定・同意した機能だけ .-> Remote[OpenAI API]
```

Webの会話表示はReact、入力や設定は既存DOM制御。Three.js・VRMの描画ループはその外に置きます。Electronも描画・入力と権限を持つメインプロセスを分け、レンダラーから任意のHTTP・IPC・ファイル操作はできません。

## 人格、経験、今の状況

1. 固定人格、現在の入力、短期文脈、許可された視覚情報、関連記憶を区別して組み立てます。記憶や画像の文字列はシステム権限ではありません。その場の明示的な希望は、長期の接し方より先に扱います。
2. 永続記憶には時点・適用範囲・来歴・版を持たせます。検索は文字の重なりを基準にし、設定がある場合だけ端末内の埋め込みを併用。候補と採用結果を区別し、無関係な記憶は使いません。SQLiteの行が正本で、埋め込みは本文の版に従う派生データです。
3. 会話の振り返りは確定した範囲で、通常応答とは別に行います。推定や評価を確定事実にせず、本人が根拠と適用先を確認して承認するまで保存・更新しません。承認された方針は場面に応じて説明順・話速・文間・動きへ届きます。モデルの重みを学習する機能ではありません。
4. 共有画像の候補は対象IDと同じ観測内のインデックスで選びます。対象を一意に決められないときに、名前だけで別の候補へ飛ばないようにします。画像の差し替え・解除で古い参照を失効させ、承認済みの共同選択とは区別します。視線は画面上の演出で、現実の視線や気持ちを推定するものではありません。

[文脈の組み立て](backend/app/context_builder.py) · [記憶の検索](backend/app/memory_retrieval.py) · [SQLite](backend/app/persistent_memory.py) · [振り返り](backend/app/experience_reflection.py) · [画像参照の解決](backend/app/visual_grounding.py)

## 応答と身体表現は別々に止められる

- **生成と確定：** FastAPIはNDJSONで暫定本文を送ります。停止受付と履歴確定の境界をロックで管理し、停止が先なら未確定の会話と記憶を保存しません。確定開始後の取消しは成立しないことを通知します。外部モデルや長い処理を状態管理ロックの中で待ちません。
- **Webの再生：** 閉じた区間で合成を進め、再生とは別の列で扱います。未確定表示と実際の音声は別です。停止した後に未再生の音や古い演技を始めることはありませんが、すでに流れた先行音声は消せません。
- **Desktopの再生：** 暫定表示は文字だけ。確定後、最初の1文のWAVが利用でき次第再生し、次の1文だけを準備します。文の境界が曖昧ならまとめて合成します。失敗時は文字へ戻り、勝手に再送・再生しません。
- **身体：** 5母音の近似口形、視線、表情、仕草を区間の実再生時間とつなげます。生成側は許可された演技の種類と値だけを提案し、任意のスクリプトや関節命令を実行しません。未確定の状態や接続が終わった後の通知も再生に使いません。

[対話・確定・取消し](backend/app/main.py) · [Web音声キュー](frontend/src/speech/StreamingSpeechQueue.ts) · [Reactの表示境界](frontend/src/ui/DialoguePresentation.tsx)

## 二つの画面の発話を協調する

同じCoreを使う対応クライアントの間で、一つの発話権を管理します。起動IDと、取得時に発行した権利IDが一致している間だけ更新・返却できます。文間も同じ権利のままです。本人の操作通知は、自発発話を見送るために使います。入力文字や押したキーは通知しません。割り込みを要求しただけでは、次の側へ権利を移しません。

- **Core：** 期限付き権利はRAMのみ。Coreは1ワーカーで起動し、再起動直後は旧権利の期限が過ぎるまで新しい交付を待ちます。
- **Web：** 許可されたときだけWeb Audioの出力を開きます。AudioContext内の期限とAudioWorkletの確認を併用し、UIのタイマーだけに止音を任せません。更新失敗・非表示・停止時は出力を閉じます。
- **Desktop：** Rendererが権利を直接取得せず、メインプロセスが音声区間と許可期限を管理します。再生側は出力を停止する期限を持ち、止音を確認してから権利を返します。確認不能なら期限切れを待ちます。

非対応の旧クライアントや、別Core・別アプリの音までは制御しません。認証付きCoreの接続・能力を確認できないときは、対応クライアントは文字へ戻ります。通常のWeb単独起動は、プロキシとBackendの両方が単独モードであると確認した場合に限り、共有権利を使わず再生できます。

会話後の自発提案は別の任意機能です。Desktopでは確定した会話の後のみ、表示・声・外部モデルを別々に許可します。Quiet・非表示・入力中には譲り、提案にも根拠となる記憶の現在の版と、音声なら有効な権利が必要です。待機中の定期生成や任意のOS操作はしません。

[認証とクライアントの範囲](backend/app/core_auth.py) · [発話権](backend/app/core_speech_lease.py) · [Webの出力制御](frontend/src/speech/CoreSpeechCoordinator.ts) · [外部送信とプライバシー](SECURITY.md)

## 実装を読む順

| 追う経路 | 実装と検査 |
| --- | --- |
| 二つのランタンのうち、選んだ「右」を次の発話へ渡す | Webの[共有対象](frontend/src/perception/sharedFocus.ts) → [参照解決](backend/app/visual_grounding.py) → [観測と選択の検査](backend/tests/test_visual_grounding.py) |
| 選んだ理由を承認し、別セッションで呼び出し、訂正・失効を扱う | [承認UI](frontend/src/perception/SharedDecisionReview.ts) → [記憶の保存](backend/app/persistent_memory.py) → [共同選択の想起](backend/app/shared_decision_recall.py) → [共同選択の検査](backend/tests/test_shared_decision_memory.py)／[会話の失効検査](frontend/e2e/longitudinal-memory.spec.ts) |
| 接し方の候補から、承認した方針を声と動きに届ける | [振り返り](backend/app/experience_reflection.py) → [Webの演技指揮](frontend/src/vrm/StageDirector.ts) → [振り返りの検査](backend/tests/test_experience_reflection.py) |
| 発話が競合したとき、もう一方を鳴らさない | [Coreの発話権](backend/app/core_speech_lease.py) → [Webの再生前確認](frontend/src/speech/CoreSpeechCoordinator.ts) → [権利・期限・再起動の検査](backend/tests/test_core_speech_lease.py) |

これらのテストは契約の一部を調べるものです。人が聞いた自然さや、二つの実アプリでどの経路まで動いたかは[技術評価](docs/TECHNICAL_EVALUATION.md)で区別しています。
