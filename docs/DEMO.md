# 試し方とデモ

初めてなら、APIキー不要の定型応答で動くことを確かめてから、手元にあるVRMやVOICEVOXを足してください。**記憶を二つの画面で使う確認に、外部AIは必要ありません。** 画像の理解や実モデルの対話を試す場合は別途用意します。実測の条件と未確認事項は[技術評価](TECHNICAL_EVALUATION.md)にまとめています。

## まず文字で話す

[READMEのセットアップ](../README.md#まず無料で試す)どおりにMock（定型応答）で起動します。「何ができるの？」と送信して文字の返答を確認し、次の返答を待つ間に停止を試します。過去の会話は画面の履歴から開けます。3Dが代替表示でも文字対話は使えます。「体験」タブの謎解きは、定型応答のまま遊べます。

記憶を試すだけなら、「覚えておいて：月灯り文庫の試作では青い栞を選んだ」と送り、設定 → 記憶で確認します。別の会話で同じ話題について尋ねてから、設定で訂正または利用停止して、もう一度尋ねます。ここでは架空の内容だけを使ってください。

## キャラクター・音声を用意する

- **VRM：** 利用条件を確認した `.vrm` を画面へドロップ、または `frontend/public/models/private/character.vrm` に置きます。モデル本体は同梱せず、この場所から配布用ビルドへ自動コピーしません。
- **読み上げ：** [VOICEVOX](https://voicevox.hiroshiba.jp/)を起動し、`http://127.0.0.1:50021/docs` が開くことを確認します。Webの設定 → 音声で「声を試す」。接続が後から有効になったら「再接続」を使います。既定は **VOICEVOX:冥鳴ひまり**（ノーマル、話者14）。
- **録音：** Webでマイクを押すまで録音しません。認識後は下書きに入るので、誤認識を直してから送信します。最初に認識モデルの取得が必要です。先に準備するなら `.\setup.ps1 -PrepareTranscriptionModel`、起動時に準備済みモデルを読ませるなら `.\start_demo.ps1 -PrepareVoiceInput`。どちらも録音せず、認識は端末内です。

VRM・声・生成音声の利用条件は、[第三者通知](../THIRD_PARTY_NOTICES.md)を確認してください。

## Webで同じものを見て、選んだ理由だけを残す

1. Webで画像認識を設定します。端末内ならOllamaと入手済みの画像対応モデルを使い、起動前に `VISION_MODEL` を設定します。OpenAIで画像を確認する場合は後述の個人接続と `APP_ENABLE_OPENAI_VISION=1` が必要です。どちらも用意していない場合、画像の認識はできません。
2. 「見せる」→「画像を選ぶ」から、自作の図で青・赤の栞を表示します。プレビューを確認して、端末内で読むなら「画像を確認」。外部Visionを選ぶ場合は「この画像をOpenAIに送ることを許可する」を選び、「OpenAIで画像を確認」を押します。さらに説明文をOpenAI対話で使う場合は、「この画像の説明だけをOpenAIに送る」も別に選びます。
3. 右の対象を選び、「この画像について、暗い机でも見つけやすかったから、青い栞に決めた」と送信します。応答後に「共有中」→「選んだ理由を残す」。話題（例：月灯り文庫の栞）、選択、理由を確認し、「この内容を記憶する」を押します。会話全文・画像・観測結果は長期記憶に保存しません。
4. 共有を解除します。次の会話で「月灯り文庫で前に選んだ栞は何だった？ 理由も教えて」と尋ねます。別の画像を見せるなら、古い選択と今の観測を分けて尋ねます。

接し方を試す場合は、設定 → 記憶 →「会話をまとめて振り返る」で「この会話で使う」を有効にし、「今後の技術説明では文と文の間を長めに空けてほしい」と伝えます。返答が確定したら「今の会話を振り返る」を押します。候補と根拠を確認して承認し、「対話の補助」の「会話に合わせて調整する」と「保存した記憶を使う」を有効にして、技術説明と雑談、または今回限りの指示で違いを試します。候補が出ない・合わない場合は承認する必要はありません。

## 任意の対話モデル

既に動いているBackendがある場合は自分が起動したターミナルで終了し、同じPowerShellから環境変数を指定して起動し直します。設定表は [backend/.env.example](../backend/.env.example) を参照。このアプリは `.env` を自動では読み込みません。

- **端末内Ollama：** インストール済みのモデル名を `OLLAMA_DIALOGUE_MODEL` に入れ、`$env:DIALOGUE_PROVIDER = 'ollama'`。通常起動は `.\start_demo.ps1`。取得済みのモデルを会話前に読ませるオプションは `.\start_demo.ps1 -PrepareLocalDialogue`。利用可能なメモリにより待ち時間が変わります。
- **OpenAI：** PowerShell 7で下記を使用します。明示設定した個人Projectに利用料金が発生します。会社のキーを使わず、設定値をスクリーンショットや履歴に含めないでください。通常対話の設定だけで、外部Vision・外部振り返り・外部提案が自動で許可されることはありません。

```powershell
$env:DIALOGUE_PROVIDER = 'openai'
$env:ADAPTIVE_OPENAI_PERSONAL = '1'
$env:ADAPTIVE_PERSONAL_OPENAI_ORG_ID = Read-Host '個人Organization ID' -MaskInput
$env:ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID = Read-Host '個人Project ID' -MaskInput
$env:ADAPTIVE_PERSONAL_OPENAI_API_KEY = Read-Host '個人ProjectのAPIキー' -MaskInput
.\start_demo.ps1
```

費用は[OpenAIの公式料金表](https://developers.openai.com/api/docs/pricing)を確認してください。設定を試すだけならOpenAIを有効にする必要はありません。Mockに戻すには停止して、`$env:DIALOGUE_PROVIDER = 'mock'` で再起動します。入力したキーをそのPowerShellに残さないよう、作業後はウィンドウを閉じてください。

## Desktopとつなぐ

発話協調に対応した [Shizuku Desktop](https://github.com/yutoo77/shizuku-desktop) と組み合わせます。古い版が混じる場合、その旧クライアントを含めた協調は保証しません。WebとDesktopには別々の、32〜128文字のランダムなURL-safeトークン（英数字、`-`、`_`）を用意します。利用者が二つのPowerShellで入力する値で、ソースや環境設定ファイルには含めません。

Adaptiveのソースルート（PowerShell 7）：

```powershell
$env:DIALOGUE_PROVIDER = 'mock'
$env:MEMORY_DB_PATH = ':memory:'  # 動作確認用。永続の記憶は読み書きしません。
$env:ADAPTIVE_CORE_WEB_TOKEN = Read-Host 'Web専用トークン' -MaskInput
$env:ADAPTIVE_CORE_DESKTOP_TOKEN = Read-Host 'Desktop専用トークン' -MaskInput
.\start_demo.ps1
```

別のPowerShellでDesktopのソースルート（DesktopのREADMEに従って依存は準備済み）：

```powershell
$env:ADAPTIVE_CORE_URL = 'http://127.0.0.1:8000'
$env:ADAPTIVE_CORE_WEB_URL = 'http://127.0.0.1:5173'
$env:ADAPTIVE_CORE_DESKTOP_TOKEN = Read-Host 'Adaptiveに入力したDesktop専用トークン' -MaskInput
npm start -- --open-dialogue
```

1. Webで架空の題材を記憶に保存します。画像認識を用意していなければ、「覚えておいて：月灯り文庫の試作では青い栞を選んだ。暗い机でも見つけやすかったから」と送って、記憶を確認します。
2. Desktopの会話 → 右上の「…」→「返答」→「Adaptiveと共有」。Webで残した題材を尋ねます。Desktopは各会話窓の初期状態ではお試し（定型応答）、音声オフです。
3. Desktopの「共有する記憶」から理由を編集し、Webで記憶一覧を読み直します。利用停止にした後は、新しい会話から同じ題材を聞いて、古い記憶が使われないことを確認できます。二つの画面の普段の会話履歴は混ざりません。

VOICEVOXを起動してからDesktopの音声をオンにします。Webが読み上げている途中にDesktopで送信した場合、新しい返答は文字で出て、後から勝手に読み上げません。停止・終了後に、新しい返答で再度試します。Coreを再起動した後は旧接続に再送せず、新しい接続を確認してから必要な下書きだけを送ります。Core起動直後は古い権利が切れるまで読み上げを待つ場合があります。

Desktopの会話後の提案は実験機能です。提案の表示と声は別々にオンにし、静かにしたいときはオフに戻せます。会話窓が前面にない場合、Quiet、非表示・停止・入力中には譲ります。常駐中の定期生成はありません。外部モデルによる有用な提案はまだ評価が足りないため、通常のデモには用いません。

## 自動テスト

`.\setup.ps1 -Development` で開発用の依存とPlaywright用Chromiumを準備します。ルートで `.\.venv\Scripts\python -m pytest backend/tests`、`frontend` で `npm run check` と `npm run test:e2e`。追加のエンジン・APIキーなしで基本の回帰テストが可能です。利用条件を確認したVRMが必要なケースは、モデルがないとスキップします。候補版の通し試験と音声・記憶の実測は[技術評価](TECHNICAL_EVALUATION.md)をご覧ください。
