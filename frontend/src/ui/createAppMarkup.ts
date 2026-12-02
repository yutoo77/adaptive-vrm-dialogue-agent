import {
  CHARACTER_STATES,
  PERFORMANCE_EMOTIONS,
  PERFORMANCE_GESTURES,
  PERFORMANCE_PREVIEW_INTENSITIES,
  type CameraSettings,
  type PerformanceEmotion,
  type PerformanceGesture,
} from "../types/character";
import { getCharacterStatePreset } from "../vrm/CharacterStatePresets";
import { icon } from "./icons";

export function createAppMarkup(): string {
  const stateButtons = CHARACTER_STATES.map((state) => {
    const preset = getCharacterStatePreset(state);
    return `<button class="state-button" type="button" data-character-state="${state}" aria-pressed="false">
      <span class="state-dot" data-tone="${preset.tone}"></span>
      <span><strong>${preset.shortLabel}</strong><small>${preset.label}</small></span>
    </button>`;
  }).join("");

  return `
    <div class="app-shell">
      <header class="app-header">
        <div class="brand-block">
          <span id="character-monogram" class="brand-monogram" aria-hidden="true">AC</span>
          <div class="brand-copy">
            <div class="brand-title-row">
              <h1 id="character-name">Adaptive Character</h1>
            </div>
            <p id="character-tagline" hidden></p>
          </div>
        </div>
        <div class="workspace-tabs" role="tablist" aria-label="画面の切り替え">
          <button id="mode-dialogue" type="button" role="tab" data-workspace-mode="dialogue" aria-controls="dialogue-workspace" aria-selected="true">対話</button>
          <button id="mode-experience" type="button" role="tab" data-workspace-mode="experience" aria-controls="experience-workspace" aria-selected="false" tabindex="-1">体験</button>
        </div>
        <button id="settings-open" class="quiet-button" type="button" data-settings-target="voice" aria-haspopup="dialog" aria-label="設定">
          ${icon("settings")}<span>設定</span>
        </button>
      </header>

      <main id="dialogue-workspace" class="workspace" role="tabpanel" aria-labelledby="mode-dialogue">
        <section class="viewer-card" aria-label="キャラクタービューアー">
          <div id="character-viewport" class="character-viewport" tabindex="0">
            <div class="stage-surface" aria-hidden="true"></div>
            <div class="stage-world" aria-hidden="true">
              <span class="stage-moon"></span>
            </div>
            <div id="empty-guide" class="empty-guide">
              ${icon("avatar")}
              <strong>キャラクターを追加</strong>
              <p>VRMファイルをドロップするか、選んでください。</p>
              <button class="primary-button" type="button" data-pick-model>VRMファイルを選ぶ</button>
              <small>端末内だけで表示します · 最大200MB</small>
            </div>
            <div id="loading-overlay" class="loading-overlay" hidden>
              <div class="loading-card">
                <span class="loading-orbit" aria-hidden="true"></span>
                <strong id="loading-text">モデルを読み込んでいます</strong>
                <div class="progress-track"><span id="loading-progress"></span></div>
              </div>
            </div>
            <div id="fatal-panel" class="fatal-panel" hidden>
              <strong>3D表示を開始できませんでした</strong>
              <p id="fatal-message"></p>
            </div>
            <div class="drop-hint" aria-hidden="true">ここへドロップ</div>
          </div>
          <div class="viewer-footer">
            <div class="stage-state-card" role="status">
              <span id="stage-state" class="stage-state"></span>
              <p id="stage-message" class="visually-hidden"></p>
            </div>
            <div id="performance-status" class="performance-status" data-emotion="neutral" aria-live="polite" hidden>
              <span id="performance-source">反応</span>
              <strong id="performance-emotion">自然</strong>
              <small id="performance-detail"></small>
            </div>
            <button class="quiet-button stage-settings-button" type="button" data-settings-target="character" aria-label="キャラクターを調整" title="キャラクターを調整" aria-haspopup="dialog">
              ${icon("sliders")}<span>表示を調整</span>
            </button>
          </div>
        </section>

        <section class="control-panel" aria-label="会話と入力">
          <section class="dialogue-section">
            <div class="conversation-header">
              <div class="conversation-heading">
                <p class="connection-status"><small id="dialogue-provider" class="dialogue-provider" data-status="offline" aria-describedby="dialogue-privacy">確認中</small><span id="dialogue-provider-note"></span></p>
              </div>
              <div class="conversation-actions">
                <button id="vision-open" class="vision-trigger quiet-button" type="button" aria-haspopup="dialog" aria-controls="vision-dialog">
                  <img id="vision-thumbnail" alt="" hidden /><span id="vision-open-label">見せる</span>
                </button>
                <button id="conversation-reset" class="conversation-reset quiet-button" type="button" aria-label="新しい会話" title="新しい会話" disabled>
                  ${icon("newConversation")}<span class="conversation-reset-label">新しい会話</span>
                </button>
              </div>
            </div>
            <span id="dialogue-memory" hidden>直近 0 / 10往復（RAM）</span>
            <div id="dialogue-presentation"></div>
            <div class="composer">
            <div class="composer-surface">
            <div class="composer-tools">
              <label class="response-style-control" for="response-style-select">
                <span>話し方</span>
                <select id="response-style-select" aria-label="話し方" title="次の返答の長さや説明の仕方を選択">
                  <option value="concise">短め</option>
                  <option value="balanced" selected>ふつう</option>
                  <option value="detailed">詳しく</option>
                  <option value="beginner">やさしく</option>
                </select>
              </label>
              <button id="speech-control" class="speech-control quiet-button" type="button" disabled hidden>音声待機</button>
            </div>
            <form id="dialogue-form" class="dialogue-form">
              <label class="visually-hidden" for="dialogue-input">メッセージ</label>
              <textarea
                id="dialogue-input"
                class="dialogue-input"
                rows="1"
                maxlength="1000"
                placeholder="メッセージを入力…"
                aria-describedby="composer-hint"
                disabled
              ></textarea>
              <button id="voice-input-control" class="voice-input-button" type="button" aria-label="音声入力は現在利用できません" title="音声入力は現在利用できません" disabled>
                ${icon("microphone")}
              </button>
              <button id="dialogue-submit" class="send-button" type="submit" data-mode="send" aria-label="送信" title="送信" disabled>${icon("send")}</button>
            </form>
            </div>
            <div id="living-offer" class="composer-tools" hidden>
              <button id="living-offer-use" class="quiet-button" type="button">前の話の続きを話す</button>
              <button id="living-offer-pause" class="quiet-button" type="button">いまはいい</button>
            </div>
            <p id="composer-hint" class="composer-hint">Enterで送信<span aria-hidden="true"> · </span>Shift + Enterで改行</p>
            <div id="dialogue-recovery" class="dialogue-recovery" hidden>
              <p id="dialogue-error" class="dialogue-error" role="alert" hidden></p>
              <button id="dialogue-reconnect" class="quiet-button" type="button" hidden>再接続</button>
            </div>
            <div id="voice-input-status" class="voice-input-status" data-voice-input-state="checking" role="status">
              <span class="voice-input-status-dot" aria-hidden="true"></span>
              <p id="voice-input-status-summary">音声入力を確認しています</p>
              <button class="status-detail-button" type="button" data-settings-target="voice" aria-label="音声入力の詳細" aria-haspopup="dialog">詳細</button>
            </div>
            <div id="speech-status" class="speech-status" data-speech-state="checking" role="status">
              <span class="speech-status-dot" aria-hidden="true"></span>
              <p id="speech-status-summary">音声出力を確認しています</p>
              <button class="status-detail-button" type="button" data-settings-target="voice" aria-label="音声出力の詳細" aria-haspopup="dialog">詳細</button>
            </div>
            </div>
          </section>
        </section>
      </main>

      <main id="experience-workspace" role="tabpanel" aria-labelledby="mode-experience" hidden></main>

      <dialog id="vision-dialog" class="settings-dialog vision-dialog" aria-labelledby="vision-title">
        <header class="settings-header">
          <h2 id="vision-title">しずくに見せる</h2>
          <button id="vision-close" class="quiet-button" type="button" autofocus>閉じる</button>
        </header>
        <div class="vision-body">
          <label class="voice-auto-stop-row"><input type="checkbox" id="expressive-motion" />しぐさを豊かに</label>
          <section class="settings-section stagecraft-controls" id="stagecraft-controls" hidden>
            <label class="microphone-select-row">演技
              <select id="stagecraft-version"><option value="stage">新しい演技</option><option value="legacy">前回の演技</option></select>
            </label>
            <div class="vision-actions">
              <select id="stagecraft-preview-choice" aria-label="試す演技"></select>
              <button id="stagecraft-preview" type="button">試す</button>
            </div>
            <p id="stagecraft-preview-status" class="persistent-memory-note" role="status"></p>
          </section>
          <p id="motion-preference" class="persistent-memory-note" hidden></p>
          <section class="settings-section vision-image" aria-labelledby="vision-image-title">
            <h3 id="vision-image-title">共有画像</h3>
            <label for="vision-file">画像を選ぶ</label>
            <input type="file" id="vision-file" accept="image/jpeg,image/png,image/webp" />
            <button id="vision-display" type="button">画面を1枚選ぶ</button>
            <img id="vision-preview" alt="共有する画像" hidden />
            <div class="vision-actions">
              <button id="vision-observe" type="button" disabled>画像を確認</button>
              <button id="vision-clear" type="button" disabled>共有を解除</button>
            </div>
            <div id="vision-external-row" hidden>
              <label class="voice-auto-stop-row"><input type="checkbox" id="vision-external-consent" />この画像をOpenAIに送ることを許可する</label>
              <p class="persistent-memory-note">縮小した画像そのものを1回送ります。従量課金が発生する場合があり、送信後は取り消せません。</p>
              <button id="vision-external-observe" type="button" disabled>OpenAIで画像を確認</button>
            </div>
            <p id="vision-status" class="persistent-memory-note" role="status">確認した画像の説明を「この画像について」で使えます。</p>
            <label id="vision-focus-row" class="microphone-select-row" hidden>
              一緒に見るもの
              <select id="vision-focus"></select>
            </label>
            <label id="vision-openai-row" class="voice-auto-stop-row" hidden>
              <input type="checkbox" id="vision-openai-consent" />この画像の説明だけをOpenAIに送る
            </label>
            <div id="vision-decision-review" class="vision-decision-review" hidden>
              <button id="vision-decision-toggle" class="quiet-button" type="button" aria-controls="vision-decision-form" aria-expanded="false">選んだ理由を残す</button>
              <form id="vision-decision-form" aria-label="一緒に選んだ記録" hidden autocomplete="off">
                <blockquote id="vision-decision-quote" aria-label="このときのあなたの発言" hidden></blockquote>
                <label for="vision-decision-topic">話題</label>
                <input id="vision-decision-topic" type="text" required />
                <label for="vision-decision-choice">選んだもの</label>
                <input id="vision-decision-choice" type="text" required />
                <label for="vision-decision-reason">理由（自分の言葉で）</label>
                <textarea id="vision-decision-reason" rows="2" required></textarea>
                <p class="persistent-memory-note">ここに書いた内容だけを記憶します。画像は残りません。</p>
                <div class="vision-actions">
                  <button id="vision-decision-save" type="submit">この内容を記憶する</button>
                  <button id="vision-decision-cancel" class="quiet-button" type="button">やめる</button>
                </div>
              </form>
              <p id="vision-decision-status" class="persistent-memory-note" role="status" tabindex="-1"></p>
            </div>
          </section>
          <div id="character-camera-panel"></div>
        </div>
      </dialog>

      <dialog id="settings-dialog" class="settings-dialog" aria-labelledby="settings-title">
        <header class="settings-header">
          <h2 id="settings-title">設定</h2>
          <button id="settings-close" class="icon-button" type="button" aria-label="設定を閉じる" autofocus>${icon("close")}</button>
        </header>
        <div class="settings-tabs" role="tablist" aria-label="設定の種類">
          <button id="settings-tab-voice" type="button" role="tab" data-settings-tab="voice" aria-controls="settings-voice" aria-selected="true">${icon("audio")}音声</button>
          <button id="settings-tab-memory" type="button" role="tab" data-settings-tab="memory" aria-controls="settings-memory" aria-selected="false" tabindex="-1">${icon("memory")}記憶</button>
          <button id="settings-tab-character" type="button" role="tab" data-settings-tab="character" aria-controls="settings-character" aria-selected="false" tabindex="-1">${icon("avatar")}キャラクター</button>
        </div>
        <div class="settings-body">
          <section id="settings-voice" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-voice" tabindex="0">
              <details id="voice-tools" class="conversation-tool-panel" open>
                <summary>音声入力</summary>
                <div class="conversation-tool-content">
                  <p id="voice-input-status-message" class="settings-status-message">音声入力を確認しています</p>
                  <label class="microphone-select-row" for="microphone-select">
                    <span>入力マイク</span>
                    <select id="microphone-select" aria-label="入力に使うマイク" disabled>
                      <option value="">既定のマイク</option>
                    </select>
                  </label>
                  <label class="voice-auto-stop-row" for="voice-auto-stop">
                    <input id="voice-auto-stop" type="checkbox" checked />
                    <span>無音で自動停止</span>
                  </label>
                </div>
              </details>

              <section class="settings-section">
                <h3>音声出力</h3>
                <p id="speech-status-message" class="settings-status-message">音声出力を確認しています</p>
                <fieldset id="voice-options" class="voice-options" disabled>
                  <legend class="visually-hidden">キャラクターの声</legend>
                  <label for="voice-choice">声</label>
                  <select id="voice-choice"><option value="">声を読み込んでいます</option></select>
                  <div class="voice-range">
                    <div class="range-row"><label for="voice-speed">速さ</label><output id="voice-speed-value" for="voice-speed">0.96×</output></div>
                    <input id="voice-speed" type="range" min="0.6" max="1.6" step="0.01" value="0.96" />
                  </div>
                  <div class="voice-range">
                    <div class="range-row"><label for="voice-pitch">高さ</label><output id="voice-pitch-value" for="voice-pitch">-0.01</output></div>
                    <input id="voice-pitch" type="range" min="-0.15" max="0.15" step="0.01" value="-0.01" />
                  </div>
                  <div class="voice-range">
                    <div class="range-row"><label for="voice-intonation">抑揚</label><output id="voice-intonation-value" for="voice-intonation">0.94×</output></div>
                    <input id="voice-intonation" type="range" min="0" max="1.5" step="0.01" value="0.94" />
                  </div>
                  <div class="voice-settings-actions">
                    <button id="voice-preview" type="button">声を試す</button>
                    <button id="voice-reset" class="text-button" type="button">しずくの標準に戻す</button>
                  </div>
                </fieldset>
                <div class="voice-settings-footer"><small id="voice-credit"></small><button id="voice-refresh" class="text-button" type="button">再接続</button></div>
                <p id="voice-settings-note" class="settings-status-message" role="status">設定を開くと声を選べます。</p>
              </section>
              <section class="settings-section connection-note">
                <h3>接続とデータ</h3>
                <p id="dialogue-privacy">Backendへの接続を確認しています。</p>
              </section>
          </section>
          <section id="settings-memory" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-memory" tabindex="0" hidden>
              <details class="conversation-tool-panel">
                <summary>接し方の振り返り</summary>
                <div class="conversation-tool-content">
                  <label class="voice-auto-stop-row"><input id="reflection-enabled" type="checkbox" />接し方を振り返る・承認済みの好みを使う</label>
                  <p class="persistent-memory-note">承認した内容だけ保存します。</p>
                  <p id="reflection-status" class="persistent-memory-note" role="status"></p>
                  <div id="reflection-candidates"></div>
                  <div id="reflection-policy"></div>
                </div>
              </details>
              <details class="conversation-tool-panel" id="experience-reflection-panel">
                <summary>会話をまとめて振り返る</summary>
                <div class="conversation-tool-content">
                  <label class="voice-auto-stop-row">
                    <input id="experience-reflection-enabled" type="checkbox" />この会話で使う
                  </label>
                  <p class="persistent-memory-note">設定後に確定した複数の発言を一時的に保持し、共通する好み・目標・出来事の候補をまとめます。承認した内容だけを保存します。</p>
                  <p id="experience-reflection-cleanup-status" class="persistent-memory-note" role="status" hidden></p>
                  <section id="experience-reflection-controls" class="reflection-controls" aria-label="会話をまとめた振り返り" hidden>
                    <label class="voice-auto-stop-row"><input id="experience-reflection-automatic" type="checkbox" />自動で振り返る</label>
                    <label class="voice-auto-stop-row"><input id="experience-reflection-automatic-external" type="checkbox" />自動の振り返りにOpenAIへの送信を許可する</label>
                    <label class="voice-auto-stop-row"><input id="experience-reflection-assistant" type="checkbox" />しずくの返答も振り返りに使う</label>
                    <label class="voice-auto-stop-row">
                      <input id="experience-reflection-external" type="checkbox" aria-describedby="experience-reflection-privacy" />振り返り用の外部送信を許可する
                    </label>
                    <p id="experience-reflection-privacy" class="persistent-memory-note">同意しない限り端末内で処理します。外部送信を許可すると、対象の発言（最大10件・合計4,000字）・短い動作タグ・関連する承認済み記憶を送り、課金が発生する場合があります。返答は別途許可した場合のみ。画像と録音は送りません。</p>
                    <div class="vision-actions">
                      <button id="experience-reflection-start" type="button" disabled>今の会話を振り返る</button>
                      <button id="experience-reflection-cancel" type="button" hidden>処理を中止</button>
                    </div>
                    <p id="experience-reflection-status" class="persistent-memory-note" role="status"></p>
                    <p id="experience-reflection-review-status" class="persistent-memory-note" role="status"></p>
                    <div id="experience-reflection-proposals"></div>
                  </section>
                </div>
              </details>
              <details class="conversation-tool-panel" id="behavior-reflection-panel">
                <summary>行動の振り返り</summary>
                <div class="conversation-tool-content">
                  <p class="persistent-memory-note">「会話をまとめて振り返る」の「この会話で使う」も有効にしてから話してください。選んだ根拠だけを保存し、接し方は承認してから変更します。</p>
                  <p id="behavior-reflection-status" class="persistent-memory-note" role="status"></p>
                  <div id="behavior-reflection-current"></div>
                </div>
              </details>
              <details class="conversation-tool-panel">
                <summary>対話の補助</summary>
                <div class="conversation-tool-content">
                  <fieldset id="applied-dialogue-options" class="applied-dialogue-options" aria-describedby="applied-dialogue-note">
                    <legend class="visually-hidden">対話の補助</legend>
                    <label class="voice-auto-stop-row"><input id="use-persistent-memory" type="checkbox" checked />保存した記憶を使う</label>
                    <label class="voice-auto-stop-row"><input id="suggest-memory" type="checkbox" />記憶の候補を提案する</label>
                    <label class="voice-auto-stop-row"><input id="adaptive-context" type="checkbox" />会話に合わせて調整する</label>
                    <label class="voice-auto-stop-row"><input id="learning-tools" type="checkbox" />学習資料の検索を許可する</label>
                  </fieldset>
                  <p id="applied-dialogue-note" class="persistent-memory-note">候補は承認するまで保存しません。各設定は再読み込みで元に戻ります。</p>
                  <p class="persistent-memory-note">資料検索を許可したら「資料を調べて：SQLiteのトランザクション」のように入力してください。</p>
                  <p id="applied-openai-note" class="persistent-memory-note" hidden>OpenAIモードでは、応答に使う発言・記憶・資料を外部送信します。話題の確認や資料検索で追加のAPI利用が発生することがあります。</p>
                  <label class="voice-auto-stop-row"><input id="living-deep" type="checkbox" disabled />複雑な相談に上位モデルを許可する</label>
                  <label class="voice-auto-stop-row"><input id="living-initiative" type="checkbox" />会話の区切りに前の話題を提案する</label>
                  <div id="living-model-option" hidden>
                    <label class="voice-auto-stop-row"><input id="living-model-initiative" type="checkbox" disabled />提案の判断にOpenAIを使う</label>
                    <p>会話の一部と関連する承認済みの記憶を送信します。課金対象です。</p>
                  </div>
                  <label class="voice-auto-stop-row"><input id="living-speak" type="checkbox" disabled />提案を声でも伝える</label>
                  <label class="microphone-select-row">提案しない時間の開始 <input id="living-quiet-start" type="time" value="22:00" /></label>
                  <label class="microphone-select-row">終了 <input id="living-quiet-end" type="time" value="08:00" /></label>
                  <label class="microphone-select-row">集中するときに提案を休む時間
                    <select id="living-focus-duration"><option value="5">5分</option><option value="15" selected>15分</option><option value="30">30分</option></select>
                  </label>
                  <button id="living-resume" class="quiet-button" type="button" hidden>提案を再開</button>
                </div>
              </details>
              <section id="memory-candidate-review" class="settings-section persistent-memory-panel" aria-labelledby="memory-candidate-title" hidden>
                <h3 id="memory-candidate-title">記憶の候補</h3>
                <form id="memory-candidate-form" class="persistent-memory-content">
                  <p id="memory-candidate-note" class="persistent-memory-note">内容を確認してから保存できます。</p>
                  <label for="memory-candidate-content" class="visually-hidden">記憶の候補を編集</label>
                  <textarea id="memory-candidate-content" rows="3" maxlength="500" required></textarea>
                  <label id="memory-candidate-replacement" class="microphone-select-row" hidden>
                    保存方法
                    <select id="memory-candidate-target"></select>
                  </label>
                  <p id="memory-candidate-previous" class="persistent-memory-note" hidden></p>
                  <div class="persistent-memory-item-actions">
                    <button id="memory-candidate-reject" type="button">保存しない</button>
                    <button id="memory-candidate-approve" type="submit">承認して保存</button>
                  </div>
                </form>
              </section>
              <p id="memory-operation-error" class="dialogue-error" role="status" hidden></p>
              <details class="conversation-tool-panel persistent-memory-panel" open>
                <summary><span>保存した記憶</span><small id="persistent-memory-count">0件</small></summary>
                <div class="persistent-memory-content">
                  <p class="persistent-memory-note">明示して追加した内容だけを端末内に保存します。</p>
                  <form id="persistent-memory-form" class="persistent-memory-form">
                    <label class="visually-hidden" for="persistent-memory-input">記憶へ追加する内容</label>
                    <textarea id="persistent-memory-input" rows="2" maxlength="500" placeholder="覚えてほしいこと"></textarea>
                    <label class="microphone-select-row" for="persistent-memory-category">種類
                      <select id="persistent-memory-category">
                        <option value="general">事実・知識</option>
                        <option value="preference">好み</option>
                        <option value="goal">目標</option>
                        <option value="project">取り組み</option>
                        <option value="detail">出来事</option>
                      </select>
                    </label>
                    <button type="submit">追加</button>
                  </form>
                  <div id="persistent-memory-list" class="persistent-memory-list" aria-live="polite" aria-busy="false">
                    <p class="persistent-memory-empty">記憶を読み込んでいます。</p>
                  </div>
                  <div id="longitudinal-memory"></div>
                  <div class="persistent-memory-footer">
                    <button id="persistent-memory-refresh" type="button">再読込</button>
                    <button id="persistent-memory-clear" class="is-danger" type="button" disabled>すべて削除</button>
                  </div>
                </div>
              </details>
              <details class="conversation-tool-panel">
                <summary>直前の対話で使った情報</summary>
                <div class="conversation-tool-content" id="applied-context-trace">
                  <p class="persistent-memory-note">対話が終わると表示します。</p>
                </div>
              </details>
          </section>

          <section id="settings-character" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-character" tabindex="0" hidden>
          <details class="advanced-panel" open>
            <summary><span>モデルと動き</span></summary>
            <div class="advanced-content">
              <section class="tool-section model-section">
                <div class="tool-heading"><h3>モデル</h3></div>
                <strong id="model-status" class="model-badge" data-status="empty">モデル確認中</strong>
                <button class="file-button" type="button" data-pick-model>
                  ${icon("upload")}
                  <span><strong>VRMファイルを選ぶ</strong><small>.vrm / 最大200MB</small></span>
                </button>
                <input id="model-file" type="file" accept=".vrm,model/gltf-binary" hidden />
                <button id="default-model-button" class="secondary-button" type="button">既定モデルを読み込む</button>
                <p class="path-note"><code>public/models/private/character.vrm</code></p>
                <p class="settings-status-message">VRMは端末内だけで表示し、外部へ送信しません。</p>
              </section>

              <section class="tool-section state-section">
                <div class="tool-heading"><h3>手動で状態を確認</h3><small>会話中は自動で切り替わります</small></div>
                <div class="state-grid">${stateButtons}</div>
              </section>

              <details class="inner-tool-panel">
                <summary>演技の強さ</summary>
                <div class="inner-tool-content performance-preview-controls">
                  <p class="performance-preview-note">同じ条件で表情としぐさを見比べます。</p>
                  <div class="performance-preview-grid">
                    <label class="field-label" for="performance-preview-emotion">感情
                      <select id="performance-preview-emotion">
                        ${PERFORMANCE_EMOTIONS.map((emotion) => `<option value="${emotion}"${emotion === "happy" ? " selected" : ""}>${performanceEmotionLabel(emotion)}</option>`).join("")}
                      </select>
                    </label>
                    <label class="field-label" for="performance-preview-gesture">しぐさ
                      <select id="performance-preview-gesture">
                        ${PERFORMANCE_GESTURES.map((gesture) => `<option value="${gesture}"${gesture === "soft_bounce" ? " selected" : ""}>${performanceGestureLabel(gesture)}</option>`).join("")}
                      </select>
                    </label>
                  </div>
                  <fieldset class="performance-intensity-fieldset">
                    <legend>強さ</legend>
                    <div class="performance-intensity-buttons">
                      <button type="button" data-performance-intensity="${PERFORMANCE_PREVIEW_INTENSITIES.weak}">弱 <small>30%</small></button>
                      <button type="button" class="is-active" data-performance-intensity="${PERFORMANCE_PREVIEW_INTENSITIES.medium}" aria-pressed="true">中 <small>60%</small></button>
                      <button type="button" data-performance-intensity="${PERFORMANCE_PREVIEW_INTENSITIES.strong}">強 <small>90%</small></button>
                    </div>
                  </fieldset>
                  <label class="field-label" for="performance-motion-mode">動き
                    <select id="performance-motion-mode">
                      <option value="system" selected>OS設定に従う</option>
                      <option value="normal">通常</option>
                      <option value="reduced">控えめ</option>
                    </select>
                  </label>
                  <p id="performance-preview-status" class="performance-preview-status" aria-live="polite">中 60%・OS設定に従う</p>
                  <span id="motion-status" class="motion-badge" hidden>動きを抑えています</span>
                  <div class="performance-preview-actions">
                    <button id="performance-preview-play" class="secondary-button" type="button">再生</button>
                    <button id="performance-preview-reset" class="text-button" type="button">自動へ戻す</button>
                  </div>
                </div>
              </details>

              <details class="inner-tool-panel">
                <summary>表情</summary>
                <div class="inner-tool-content">
                  <label class="field-label" for="expression-select">表情を選択</label>
                  <select id="expression-select" disabled><option value="">モデル読み込み後に選択できます</option></select>
                  <div class="range-row">
                    <label for="expression-weight">強さ</label>
                    <output id="expression-weight-output">50%</output>
                  </div>
                  <input id="expression-weight" type="range" min="0" max="1" step="0.01" value="0.5" disabled />
                  <button id="expression-reset" class="text-button" type="button" disabled>自動表情へ戻す</button>
                </div>
              </details>

              <details class="inner-tool-panel">
                <summary>カメラ</summary>
                <div class="inner-tool-content camera-controls">
                  ${cameraRange("distance", "距離", 0.65, 1.8, 0.01, 1)}
                  ${cameraRange("heightOffset", "高さ", -0.5, 0.5, 0.01, 0)}
                  ${cameraRange("lookAtOffset", "上下の向き", -0.4, 0.4, 0.01, 0)}
                  ${cameraRange("modelOffset", "位置", -0.6, 0.6, 0.01, 0)}
                  ${cameraRange("scale", "大きさ", 0.65, 1.45, 0.01, 1)}
                  <button id="camera-reset" class="text-button" type="button">標準へ戻す</button>
                </div>
              </details>

              <details class="inner-tool-panel developer-section">
                <summary>診断情報</summary>
                <div class="inner-tool-content">
                  <p class="settings-status-message">キャラクター定義 <span id="character-version" class="character-version" hidden></span></p>
                  <div class="latency-summary" aria-label="直近の処理時間">
                    <span>処理時間</span>
                    <dl>
                      <div><dt>認識</dt><dd id="latency-transcription">—</dd></div>
                      <div><dt>初字</dt><dd id="latency-first-text">—</dd></div>
                      <div><dt>本文</dt><dd id="latency-text-complete">—</dd></div>
                      <div><dt>発話</dt><dd id="latency-speech-start">—</dd></div>
                    </dl>
                  </div>
                  <div id="developer-content" class="developer-content"></div>
                </div>
              </details>
            </div>
          </details>
          </section>
        </div>
      </dialog>
      <div id="toast" class="toast" role="status" aria-live="polite" hidden></div>
    </div>`;
}

function cameraRange(
  key: keyof CameraSettings,
  label: string,
  min: number,
  max: number,
  step: number,
  value: number,
): string {
  return `<div class="camera-field">
    <div class="range-row"><label for="camera-${key}">${label}</label><output data-camera-output="${key}">${value.toFixed(2)}</output></div>
    <input id="camera-${key}" data-camera="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${value}" />
  </div>`;
}

export function performanceEmotionLabel(emotion: PerformanceEmotion): string {
  const labels: Readonly<Record<PerformanceEmotion, string>> = {
    neutral: "自然",
    happy: "うれしい",
    gentle: "やさしい",
    curious: "興味",
    cautious: "慎重",
    confused: "困惑",
  };
  return labels[emotion];
}

function performanceGestureLabel(gesture: PerformanceGesture): string {
  const labels: Readonly<Record<PerformanceGesture, string>> = {
    none: "しぐさなし",
    small_nod: "小さくうなずく",
    head_tilt: "首をかしげる",
    soft_bounce: "軽く弾む",
  };
  return labels[gesture];
}
