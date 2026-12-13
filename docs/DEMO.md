# 月白しずくと過ごす ｜ 操作ガイド

## 最初の一往復

[セットアップ](../README.md)のMockで、下のキーボード（文字で話す）を押し、入力欄から「発表、やっと終わったよ」と送ります。短い言葉は顔の近くで、長い返答は全文や履歴から読み返せます。読み上げの停止と返答の取消は別操作です。録音の終了は「録音を停止して認識」です。

![月白しずくとの会話。部屋と入力欄を残した画面](assets/shiokaze-dialogue.png)

## 覚えていることを直す

しおり（記憶と接し方）→「記憶」を開きます。空なら右上の＋（記憶を追加）から種類を「好み」にして「読書のときは、ほうじ茶が好き」を追加。項目を開き、鉛筆から「緑茶が好き」に直して保存します。根拠のある自動記憶では「覚えたきっかけ」も確認できます。利用停止なら記録を残したまま使わず、削除なら元に戻せません。別の画面が先に更新したときは、下書きと最新の内容を見比べてから進みます。

![架空の内容を記憶の紙面で確認する](assets/shiokaze-memory.png)

- 手で追加する場合は、架空の事実を一件登録すれば、キーがなくても試せます。上の画面は操作例で、モデルによる抽出の成功判定には使っていません。
- 設定 → 記憶の「会話で使う」で保存済みの内容を参照します。「覚え方」には「自動で覚える」「候補から選ぶ」「自分で登録する」があります。自動なら一件ずつの承認は不要です。期限だけを変えるときは、一覧でその記憶を開き「日付と条件」へ。「折りたたむ」は入力欄を閉じるだけで、保存は「変更を保存」です。
- 継続的な希望や学んだ調整は「接し方」で場面を確認します。例えば「勉強のときは、これから例から入って」は継続、「今日は短く」は一時的な希望。手動の振り返りは必要なときだけ使います。自動保存や学習を止めることと、すでにある項目の削除は別です。
- 通常の学習にキーが必要かは経路によります。限定した端末内の処理と、許可した外部モデルで意味を整理する処理を区別してください。定型応答で自由な訂正・想起の品質は確認できません。

## 一緒に選ぶ

初期のMockだけでは画像を読み取れません。例えば Ollama で用意した画像対応モデルを `VISION_MODEL` に指定して再起動します。設定 → 記憶で「会話で使う」をオンにし、「覚え方」で「自動で覚える」を選びます。

1. 図形が左右に並んだ自作の画像を用意。画像を選ぶとプレビューになります。この時点では観測結果が会話に入ったわけではありません。
2. 認識先を確認し、読み取りと説明の会話利用を選択します。対話がOpenAIなら、会話に使う観測説明も外部に送られます。見分けにくいときは対象を選び直します。
3. 「今回は暗いところで使う」「右の方に決めよう」「理由は輪郭がはっきり見えるから」と別々に話してみます。自動保存を有効にし、対象、本人の決定、理由の根拠がそろった場合の記録を確認します。保存が保証されるわけではありません。
4. 画像を小さくするだけなら共有は続きます。保存を記憶の一覧で確認した後、共有を終了。サーバーを止めずに会話履歴 →「新しい会話」で前に選んだものと理由を尋ねます。外部の通常対話でこの記憶を使うには設定の「外部送信」から「過去の共同体験」を別に許可します。画像を送り直す許可ではありません。

認識と学習の[データ境界](../SECURITY.md)を参照してください。視覚参照に使う端末内の意味モデルは、設定された `REFLECTION_MODEL`、`VISION_MODEL`、Ollama対話時の対話モデルの順に選びます。外部用の `EXPERIENCE_REFLECTION_MODEL` とは別です。画像を認識できても、正しく選択を記録できるとは限りません。

## モデルと声は必要な分だけ

- **VRM**：利用条件を確認した単体のVRMを設定のキャラクターから読み込むか、起動前に `frontend/public/models/private/character.vrm` に置きます。別ファイルのテクスチャなどに依存するモデルは対象外です。モデルの再配布はしていません。
- **読み上げ**：[VOICEVOX](https://voicevox.hiroshiba.jp/) を端末で起動し、既定では `127.0.0.1:50021` に接続します。設定の音声から試聴できます。既定は **VOICEVOX:冥鳴ひまり**、話者14。接続できなければ文字で続けられます。
- **マイク**：操作したときだけ録音。端末内で文字にして、下書きを直して送信します。初回は認識モデルの取得が必要です。先に準備するなら `.\setup.ps1 -PrepareTranscriptionModel`。起動時に準備済みモデルを読み込むなら `.\start_demo.ps1 -PrepareVoiceInput`。実機入力は任意です。
- **Ollama**：例として取得済みの `qwen3.5:2b` を使うなら、対話は `$env:DIALOGUE_PROVIDER = 'ollama'`、画像認識は `$env:VISION_MODEL = 'qwen3.5:2b'`。端末内のみの構成では外部用の変数を設定しないでください。準備済みの対話モデルは `.\start_demo.ps1 -PrepareLocalDialogue` で起動時に読み込めます。

## OpenAIを使う場合だけ

課金されます。手元のモデル利用可否と[料金](https://developers.openai.com/api/docs/pricing)を先に確認してください。[設定例](../backend/.env.example)は参照用で、自動では読み込みません。個人用の専用シェル（PowerShell 7）で値を入力し、作業後は閉じます。

```powershell
$env:DIALOGUE_PROVIDER = 'openai'
$env:ADAPTIVE_OPENAI_PERSONAL = '1'
$env:ADAPTIVE_PERSONAL_OPENAI_ORG_ID = Read-Host '個人Organization ID' -MaskInput
$env:ADAPTIVE_PERSONAL_OPENAI_PROJECT_ID = Read-Host '個人Project ID' -MaskInput
$env:ADAPTIVE_PERSONAL_OPENAI_API_KEY = Read-Host '個人ProjectのAPIキー' -MaskInput
# 任意：記憶や接し方の意味整理に使うモデルを用意する場合
$env:EXPERIENCE_REFLECTION_MODEL = 'gpt-6-luna'
.\start_demo.ps1
```

通常対話自体が送信を伴います。整理用モデルを設定しただけでは、記憶・接し方の外部処理を許可したことにはなりません。散歩の飲み物のような例を試すには、設定 → 記憶の「会話で使う」と「自動で覚える」に加え、設定 → 外部送信で「記憶の整理」を許可します。「希望と感想の整理」は別の許可です。架空の習慣を話した後、記憶の一覧で保存を確認してから「新しい会話」で聞き直します。整理は非同期で、保存を見送る場合もあります。設定後に新しい接続先へ変更した場合も、許可の状態を再確認してください。Mockに戻すときは停止し、個人用の変数を引き継いでいない新しいシェルで起動します。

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

1. Webで架空の題材を記憶に保存します。手動で「月灯り文庫の試作では青い栞を選んだ。暗い机でも見つけやすかったから」と追加します。
2. Desktopの会話 → 右上の「…」→「返答」→「Adaptiveと共有」。Webで残した題材を尋ね、共有する記憶の一覧も確認します。定型応答が内容を使うかは質問の形に依存します。Desktopは各会話窓の初期状態ではお試し（定型応答）、音声オフです。
3. Desktopの「共有する記憶」から理由を編集し、Webで記憶一覧を読み直します。利用停止にした後は、新しい会話から同じ題材を聞いて、古い記憶が使われないことを確認できます。二つの画面の普段の会話履歴は混ざりません。

VOICEVOXを起動してからDesktopの音声をオンにします。Webが読み上げている途中にDesktopで送信した場合、新しい返答は文字で出て、後から勝手に読み上げません。停止・終了後に、新しい返答で再度試します。Coreを再起動した後は旧接続に再送せず、新しい接続を確認してから必要な下書きだけを送ります。Core起動直後は古い権利が切れるまで読み上げを待つ場合があります。

## 既定ポートをほかで使用中なら

`setup.ps1` の後、クリーンなPowerShellを二つ用意して、両方ともプロジェクトのルートから始めます。これはMockの単独起動用です。二つの空きポートが必要です。先に起動したアプリを強制停止しないでください。

```powershell
# 端末1
$env:DIALOGUE_PROVIDER = 'mock'
$env:MEMORY_DB_PATH = ':memory:'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 18741
```

```powershell
# 端末2
$env:BACKEND_PROXY_TARGET = 'http://127.0.0.1:18741'
cd frontend
npm run dev -- --port 15741
```

<http://127.0.0.1:15741/> を開きます。終了は両方の端末で Ctrl+C。

## 開発用の確認

Windowsで `.\setup.ps1 -Development` を実行後、ルートから：

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m ruff check backend
.\.venv\Scripts\python.exe -m pytest backend/tests
.\.venv\Scripts\python.exe -m pip_audit -r backend/requirements.txt
cd frontend
npm audit
npm run check
npm run test:e2e
```

通常のブラウザ試験はMockと隔離メモリを使います。別途モデルやフィクスチャを用意するオプトイン試験は[技術評価](TECHNICAL_EVALUATION.md)を参照。
