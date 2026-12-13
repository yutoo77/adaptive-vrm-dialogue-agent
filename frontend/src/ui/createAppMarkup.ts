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
import { createVisionMarkup } from "./createVisionMarkup";
import { memoryModeMarkup } from "./MemoryMode";
import { permissionLink, permissionsMarkup } from "./permissionPaper";
import { icon } from "./icons";

export function createAppMarkup(): string {
  const stateButtons = CHARACTER_STATES.map((state) => {
    const preset = getCharacterStatePreset(state);
    return `<button class="state-button" type="button" title="${preset.label}" data-character-state="${state}" aria-pressed="false">
      ${preset.shortLabel}
    </button>`;
  }).join("");

  return `
    <div class="app-shell">
      <header class="app-header">
        <div class="visually-hidden">
          <span id="character-monogram" aria-hidden="true">AC</span>
          <h1 id="character-name">Adaptive Character</h1>
          <p id="character-tagline" hidden></p>
        </div>
        <div id="room-connection-notice" class="room-connection-notice" hidden>
          <p id="room-connection-message" role="status"></p>
          <button type="button" class="room-connection-link" data-settings-target="connection" aria-haspopup="dialog">接続</button>
          <button id="room-connection-ack" type="button" class="icon-button" aria-label="案内を閉じる" hidden>${icon("close")}</button>
        </div>
        <nav class="room-tools" aria-label="会話と設定">
          <button type="button" id="room-menu" aria-label="メニュー" aria-expanded="false" data-room-hint="below">${icon("more")}</button>
          <span id="room-history-tool"></span>
          <button id="room-bookmark" type="button" data-settings-target="memory" data-room-hint="below"
            aria-haspopup="dialog" aria-controls="settings-dialog" aria-label="記憶と接し方">${icon("bookmark")}</button>
          <button id="settings-open" class="quiet-button" type="button" data-settings-target="home" data-room-hint="below"
            aria-haspopup="dialog" aria-label="設定">
            ${icon("sliders")}
          </button>
        </nav>
      </header>

      <main id="dialogue-workspace" class="workspace" aria-label="しずくとの対話">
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
          <div class="viewer-footer visually-hidden">
            <div class="stage-state-card" role="status">
              <span id="stage-state" class="stage-state"></span>
              <p id="stage-message" class="visually-hidden"></p>
            </div>
            <div id="performance-status" class="performance-status" data-emotion="neutral" aria-live="polite" hidden>
              <span id="performance-source">反応</span>
              <strong id="performance-emotion">自然</strong>
              <small id="performance-detail"></small>
            </div>
          </div>
        </section>

        <section class="control-panel" aria-label="会話と入力">
          <section class="dialogue-section">
            <span id="dialogue-memory" hidden>直近 0 / 10往復（RAM）</span>
            <div class="dialogue-dock">
            <div class="caption-lane">
              <div class="caption-line">
                <div id="living-offer" class="composer-tools" role="group" aria-label="しずくから" hidden>
                  <span class="initiative-mark" aria-hidden="true"></span>
                  <button id="living-offer-use" class="quiet-button" type="button">前の話の続きを話す</button>
                  <button id="living-offer-pause" class="quiet-button" type="button" aria-label="いまはいい" data-room-hint="above">${icon("close")}</button>
                </div>
                <div id="dialogue-presentation"></div>
                <button id="speech-control" class="caption-speech" type="button" data-room-hint="above" disabled hidden></button>
              </div>
            </div>
            <div class="composer">
            <div class="playback-tools">
              <button id="memory-review-open" class="quiet-button memory-review-shortcut" type="button" data-review-memory
                aria-haspopup="dialog" aria-controls="memory-candidate-review" hidden>${icon("memory")}記憶の候補</button>
              <span id="memory-candidate-announcement" class="visually-hidden" role="status"></span>
            </div>
            <p id="composer-hint" class="composer-hint">Enterで送信<span aria-hidden="true"> · </span>Shift + Enterで改行</p>
            <div id="dialogue-recovery" class="dialogue-recovery" hidden>
              <p id="dialogue-error" class="dialogue-error" role="alert" hidden></p>
              <button id="dialogue-reconnect" class="quiet-button" type="button" hidden>再接続</button>
            </div>
            <div id="voice-input-status" class="voice-input-status" data-voice-input-state="checking" role="status" hidden>
              <span class="voice-input-status-dot" aria-hidden="true"></span>
              <p id="voice-input-status-summary">音声入力を確認しています</p>
              <button class="status-detail-button" type="button" data-settings-target="voice" aria-label="音声入力の詳細" aria-haspopup="dialog">詳細</button>
            </div>
            <div id="speech-status" class="speech-status" data-speech-state="checking" role="status" hidden>
              <span class="speech-status-dot" aria-hidden="true"></span>
              <p id="speech-status-summary">音声出力を確認しています</p>
              <button class="status-detail-button" type="button" data-settings-target="voice" aria-label="音声出力の詳細" aria-haspopup="dialog">詳細</button>
            </div>
            <div class="composer-surface">
            <form id="dialogue-form" class="dialogue-form">
              <button id="vision-open" class="vision-trigger quiet-button" type="button" data-room-hint="above"
                aria-label="見せる" aria-haspopup="dialog" aria-controls="vision-dialog">
                ${icon("picture")}<span id="vision-options-icon" hidden>${icon("picture")}</span><span id="vision-open-label" class="visually-hidden">見せる</span>
              </button>
              <button id="keyboard-toggle" type="button" class="quiet-button" data-room-hint="above"
                aria-controls="dialogue-input" aria-expanded="false" aria-label="文字で話す">${icon("keyboard")}</button>
              <label class="visually-hidden" for="dialogue-input">メッセージ</label>
              <span id="dictation-announcement" class="visually-hidden" role="status" aria-atomic="true"></span>
              <textarea
                id="dialogue-input"
                class="dialogue-input"
                rows="1"
                maxlength="1000"
                placeholder="しずくに話す…"
                enterkeyhint="send"
                aria-describedby="composer-hint"
                disabled
              ></textarea>
              <button id="voice-input-control" class="voice-input-button" type="button" data-room-hint="above"
                aria-label="音声入力は現在利用できません" disabled>
                ${icon("microphone")}
              </button>
              <button id="dialogue-submit" class="send-button" type="submit" data-mode="send" aria-label="送信"
                data-room-hint="above" disabled>${icon("send")}</button>
            </form>
            </div>
            </div>
            </div>
          </section>
        </section>
      </main>


      <dialog id="memory-candidate-review" aria-labelledby="memory-candidate-title" aria-describedby="memory-candidate-preview">
        <header class="memory-sheet-head">
          <h2 id="memory-candidate-title">このことを覚えておく？</h2>
          <button type="button" id="memory-candidate-later" aria-label="保存せずに閉じる" title="あとで確認" autofocus>${icon("close")}</button>
        </header>
        <form id="memory-candidate-form">
          <div class="memory-sheet-body">
            <p id="memory-candidate-preview"></p>
            <label id="memory-candidate-editor" hidden>保存する内容
              <textarea id="memory-candidate-content" rows="3" maxlength="500" aria-label="記憶の候補を編集"></textarea>
            </label>
            <button type="button" id="memory-candidate-edit" class="memory-link" aria-expanded="false" aria-controls="memory-candidate-editor">内容を直す</button>
            <p id="memory-candidate-note" class="persistent-memory-note" hidden></p>
            <label id="memory-candidate-replacement" class="microphone-select-row" hidden>保存方法
              <select id="memory-candidate-target"></select>
            </label>
            <p id="memory-candidate-previous" class="persistent-memory-note" hidden></p>
            <p class="persistent-memory-note">残すのはこの文章だけです。会話全文や画像は保存しません。</p>
            <p id="memory-candidate-error" class="dialogue-error" role="alert" hidden></p>
          </div>
          <footer class="memory-sheet-actions">
            <button id="memory-candidate-reject" type="button">保存しない</button>
            <button id="memory-candidate-approve" type="submit">承認して保存</button>
          </footer>
        </form>
      </dialog>

      <div id="room-history-overlay"></div>
      ${createVisionMarkup()}

      <dialog id="settings-dialog" class="settings-dialog settings-renewal" aria-labelledby="settings-title" data-settings-view="voice">
        <header class="settings-header">
          <button id="settings-back" class="settings-back" data-room-hint="below" type="button" aria-label="設定一覧に戻る" hidden>
            ${icon("back")}
          </button>
          <h2 id="settings-title">設定</h2>
          <h2 id="paper-title" tabindex="-1"></h2>
          <button id="settings-close" data-room-hint="below" class="icon-button" type="button" aria-label="設定を閉じる" autofocus>${icon("close")}</button>
        </header>
        <p id="everyday-save-error" data-everyday-save-error class="paper-save-error" role="status" hidden></p>
        <div class="settings-layout">
        <div class="settings-tabs" role="tablist" aria-label="設定の種類" aria-orientation="horizontal">
          <button id="settings-tab-voice" type="button" role="tab" data-settings-tab="voice" aria-controls="settings-voice" aria-selected="true" aria-label="音声">${icon("audio")}<span>音声<small id="settings-summary-voice"></small></span></button>
          <button id="settings-tab-memory" type="button" role="tab" data-settings-tab="memory" aria-controls="settings-memory" aria-selected="false" aria-label="記憶" tabindex="-1">${icon("memory")}<span>記憶<small id="settings-summary-memory"></small></span></button>
          <button id="settings-tab-personalization" type="button" role="tab" data-settings-tab="personalization" aria-controls="settings-personalization" aria-selected="false" aria-label="接し方" tabindex="-1">${icon("sliders")}<span>接し方<small id="settings-summary-personalization"></small></span></button>
          <button id="settings-tab-initiative" type="button" role="tab" data-settings-tab="initiative" aria-controls="settings-initiative" aria-selected="false" aria-label="声かけ" tabindex="-1">${icon("conversation")}<span>声かけ<small id="settings-summary-initiative"></small></span></button>
          <button id="settings-tab-character" type="button" role="tab" data-settings-tab="character" aria-controls="settings-character" aria-selected="false" aria-label="キャラクター" tabindex="-1">${icon("avatar")}<span>キャラクター</span></button>
          <button id="settings-tab-connection" type="button" role="tab" data-settings-tab="connection" aria-controls="settings-connection" aria-selected="false" aria-label="接続" tabindex="-1">${icon("link")}<span>接続<small id="settings-summary-connection"></small></span></button>
        </div>
        <button type="button" id="settings-transfers">${icon("shield")}外部送信${icon("next")}</button>
        <div class="settings-body">
          ${permissionsMarkup()}
          <section id="settings-voice" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-voice" tabindex="0">
              <h3 class="settings-page-title">音声</h3>
              <label class="microphone-select-row response-style-control" for="response-style-select">
                <span>話し方</span>
                <select id="response-style-select" aria-label="話し方" title="次の返答の長さや説明の仕方を選択">
                  <option value="concise">短め</option><option value="balanced" selected>ふつう</option>
                  <option value="detailed">詳しく</option><option value="beginner">やさしく</option>
                </select>
              </label>
              <details id="voice-tools" class="conversation-tool-panel">
                <summary>音声入力</summary>
                <div class="conversation-tool-content">
                  <div class="voice-input-check">
                    <p id="voice-input-status-message" class="settings-status-message" role="status" tabindex="-1">音声入力を確認しています</p>
                    <p id="voice-input-target" class="paper-note" hidden>この端末の音声認識 · faster-whisper</p>
                    <button id="voice-input-retry" type="button" hidden>再接続</button>
                    <button id="voice-input-core" class="paper-row" data-paper-go="connection" type="button" hidden>Coreの接続を確認${icon("next")}</button>
                  </div>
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

              <section class="settings-section room-voice" aria-label="読み上げ">
                <div class="voice-wait">
                  <span>しずくの声</span>
                  <p id="voice-progress" class="settings-status-message" tabindex="-1" role="status"></p>
                </div>
                <fieldset id="voice-options" class="voice-options" disabled>
                  <legend class="visually-hidden">キャラクターの声</legend>
                  <label for="voice-choice">しずくの声</label>
                  <select id="voice-choice"><option value="">未取得</option></select>
                  <details id="voice-tuning" class="conversation-tool-panel">
                    <summary>声の調整</summary>
                    <div class="voice-tuning-controls">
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
                    </div>
                  </details>
                  <div class="voice-sample-actions">
                    <button id="voice-preview" type="button">声を試す</button>
                    <button id="voice-reset" class="text-button" type="button">初期値に戻す</button>
                  </div>
                </fieldset>
                <small id="voice-credit"></small>
                <p id="voice-settings-note" class="settings-status-message" role="status"></p>
                <details id="voice-connection" class="conversation-tool-panel">
                  <summary>接続の詳細</summary>
                  <div class="voice-settings-footer">
                    <p id="speech-status-message" class="settings-status-message"></p>
                    <button id="voice-refresh" class="text-button" type="button">再接続</button>
                  </div>
                  <p id="voice-error-diagnostics" hidden>照会番号：<code id="voice-error-id"></code></p>
                </details>
              </section>
          </section>
          <section id="settings-memory" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-memory" tabindex="0" hidden>
              <p id="memory-operation-error" class="dialogue-error" role="alert" hidden></p>
              <button id="memory-retry" type="button" hidden>記憶を再読込</button>
              <p id="memory-disabled-note" class="visually-hidden" hidden>会話での利用と自動学習を停止中</p>
              <div id="persistent-memory-list" aria-busy="false">
                <p class="persistent-memory-empty">読み込み中…</p>
              </div>
              <div id="memory-preferences">
                <fieldset id="applied-dialogue-options" class="applied-dialogue-options">
                  <legend class="visually-hidden">記憶の使い方</legend>
                  <label class="voice-auto-stop-row"><input id="use-persistent-memory" type="checkbox" checked />会話で使う</label>
                  ${memoryModeMarkup()}
                </fieldset>
                <hr>
                <button class="paper-row" id="memory-open-book" type="button">${icon("book")}記憶の一覧 <small id="persistent-memory-count">0件</small>${icon("next")}</button>
                <button id="memory-settings-review" class="memory-link" type="button" data-review-memory
                  aria-haspopup="dialog" aria-controls="memory-candidate-review" hidden>会話の候補を見る</button>
                ${permissionLink("auto-memory-external","OpenAIで整理")}
                ${permissionLink("shared-experience-dialogue-external","共同体験の利用")}
                <details class="conversation-tool-panel" id="memory-organize">
                  <summary>日付・整理・削除</summary>
                  <div id="longitudinal-memory"></div>
                <div class="persistent-memory-footer">
                  <button id="persistent-memory-refresh" type="button">再読込</button>
                  <button id="persistent-memory-clear" class="is-danger" type="button" disabled>記憶をすべて削除</button>
                </div>
                </details>
              </div>
              <section id="memory-clear-check" aria-labelledby="memory-clear-question" hidden>
                <h3 id="memory-clear-question">記憶をすべて削除しますか？</h3>
                <p>保存した記憶（<span id="memory-clear-count"></span>）と、接し方の希望・学習した調整・感想も削除します。元には戻せません。</p>
                <footer>
                  <button id="memory-clear-cancel" type="button">残す</button>
                  <button id="memory-clear-now" type="button">すべて削除する</button>
                </footer>
              </section>
              <template id="memory-add-template">
                  <form id="persistent-memory-form" class="paper-editor">
                    <label class="visually-hidden" for="persistent-memory-input">記憶へ追加する内容</label>
                    <textarea id="persistent-memory-input" rows="2" maxlength="500" required placeholder="覚えてほしいこと"></textarea>
                    <label class="microphone-select-row" for="persistent-memory-category">種類
                      <select id="persistent-memory-category">
                        <option value="general">事実・知識</option>
                        <option value="preference">好み</option>
                        <option value="goal">目標</option>
                        <option value="project">取り組み</option>
                        <option value="detail">出来事</option>
                      </select>
                    </label>
                    <button class="paper-primary" type="submit">追加</button>
                  </form>
              </template>
          </section>

          <section id="settings-personalization" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-personalization" tabindex="0" hidden>
              <h3 class="settings-page-title">接し方</h3>
              <div class="policy-cap" hidden>
                <button type="button" class="icon-button" data-room-hint="below" aria-label="戻る">${icon("back")}</button>
                <h3 tabindex="-1"></h3>
              </div>
              <p id="behavior-reflection-status" class="persistent-memory-note" tabindex="-1" role="status"></p>
              <button id="policy-retry" type="button" hidden>再確認</button>
              <section class="policy-overview" aria-labelledby="saved-policy-title">
                <div class="policy-heading">
                  <h4 class="visually-hidden" id="saved-policy-title">保存した希望と調整</h4>
                  <span id="policy-use-status" role="status" tabindex="-1"></span>
                </div>
                <div id="owner-preferences"></div>
                <div id="behavior-policies"></div>
                <p id="policy-operation-error" class="dialogue-error" role="status" hidden></p>
                <p class="persistent-memory-note policy-empty">希望や調整はまだありません。</p>
                <div id="paused-preferences"></div>
                <div id="reflection-policy"></div>
              </section>
              <details class="conversation-tool-panel" id="behavior-reflection-panel">
                <summary>これまでの感想と調整</summary>
                <div id="behavior-reflection-current"></div>
              </details>
              <details class="conversation-tool-panel" id="policy-learning">
                <summary>会話から学ぶ<span id="policy-grant-status"></span></summary>
                <div class="conversation-tool-content">
                <fieldset id="personalization-dialogue-options" class="applied-dialogue-options">
                  <legend class="visually-hidden">接し方の設定</legend>
                  <label class="voice-auto-stop-row"><input id="auto-learn-adaptation" type="checkbox" />伝えた希望を覚える</label>
                  <label class="voice-auto-stop-row"><input id="auto-learn-behavior" type="checkbox" />感想から少しずつ調整する</label>
                  <label class="voice-auto-stop-row"><input id="adaptive-context" type="checkbox" />場面に合わせて返答やしぐさを変える</label>
                  <p id="policy-learning-note" class="persistent-memory-note"></p>
                </fieldset>
                ${permissionLink("auto-adaptation-external","希望と感想の整理")}
                </div>
              </details>
              <details id="personalization-manual" class="conversation-tool-panel">
                <summary>手動で振り返る<span class="manual-in-use">使用中</span></summary>
                <div class="conversation-tool-content">
                  <label class="voice-auto-stop-row"><input id="reflection-enabled" type="checkbox" />毎回候補を確認し、保存した好みを使う</label>
                  <p class="persistent-memory-note">ここでの操作は自動学習の設定を変えません。</p>
                  <p id="reflection-status" class="persistent-memory-note" role="status"></p>
                  <div id="reflection-candidates"></div>
                </div>
              <details class="inner-tool-panel" id="experience-reflection-panel">
                <summary>会話をまとめて確認</summary>
                <div class="conversation-tool-content">
                  <label class="voice-auto-stop-row">
                    <input id="experience-reflection-enabled" type="checkbox" />この会話で使う
                  </label>
                  <p class="persistent-memory-note">ここからの会話を一時的に保持します。選んだ候補だけを保存します。</p>

                  <p id="experience-reflection-cleanup-status" class="persistent-memory-note" role="status" hidden></p>
                  <section id="experience-reflection-controls" class="reflection-controls" aria-label="会話をまとめた振り返り" hidden>
                    <label class="voice-auto-stop-row"><input id="experience-reflection-automatic" type="checkbox" />会話の区切りで候補を作る</label>
                    <label class="voice-auto-stop-row"><input id="experience-reflection-assistant" type="checkbox" />しずくの返答も含める</label>
                    ${permissionLink("experience-reflection-automatic-external","振り返りの外部送信")}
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
              <details class="inner-tool-panel" id="manual-behavior-panel">
                <summary>感想を選んで調整</summary>
                <p class="persistent-memory-note">「会話をまとめて確認」の「この会話で使う」もオンにしてから話してください。</p>
                <div id="manual-behavior-actions"></div>
              </details>
              </details>
          </section>

          <section id="settings-initiative" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-initiative" tabindex="0" hidden>
              <h3 class="settings-page-title">声かけ</h3>
              <label class="voice-auto-stop-row"><input id="living-initiative" type="checkbox" aria-controls="initiative-options" />会話の合間に声をかける</label>
              <div class="initiative-pause">
                <p id="living-pause-note" class="persistent-memory-note" role="status"></p>
                <button id="living-resume" class="quiet-button" type="button" hidden>声かけを再開</button>
              </div>
              <div id="initiative-options" hidden>
                <section class="settings-section settings-initiative-controls">
                  <label class="voice-auto-stop-row"><input id="living-speak" type="checkbox" disabled />声でも伝える</label>
                  <label class="voice-auto-stop-row"><input id="living-keep-visible" type="checkbox" />声かけを画面に残す</label>
                </section>
                <section class="settings-section settings-initiative-controls">
                  <h4 id="initiative-hours">休止時間</h4>
                  <div class="settings-quiet-hours" role="group" aria-labelledby="initiative-hours">
                    <label class="microphone-select-row">開始 <input id="living-quiet-start" type="time" value="22:00" /></label>
                    <label class="microphone-select-row">終了 <input id="living-quiet-end" type="time" value="08:00" /></label>
                  </div>
                  <label class="microphone-select-row">集中モードの長さ
                    <select id="living-focus-duration"><option value="5">5分</option><option value="15" selected>15分</option><option value="30">30分</option></select>
                  </label>
                  <p id="quiet-all-day" class="persistent-memory-note" hidden>開始と終了が同じため、一日中休止します。</p>
                </section>
                ${permissionLink("living-model-initiative","OpenAIで判断")}
              </div>
          </section>

          <section id="settings-connection" class="settings-page" role="tabpanel" aria-labelledby="settings-tab-connection" tabindex="0" hidden>
              <h3 class="settings-page-title">接続</h3>
              <section class="settings-section connection-note">
                <div class="settings-provider-row">
                  <h4 id="dialogue-provider" class="dialogue-provider" data-status="offline" aria-describedby="dialogue-privacy">確認中</h4>
                  <span id="dialogue-provider-note"></span>
                </div>
                <p id="dialogue-privacy">接続を確認しています。</p>
                <p id="applied-openai-note" class="persistent-memory-note" hidden>話題の確認や資料検索で追加のAPI利用が発生することがあります。</p>
                <button id="settings-connection-reconnect" class="quiet-button" type="button">接続を確認</button>
              </section>
              <details class="conversation-tool-panel">
                <summary>対話の補助</summary>
                <div class="conversation-tool-content">
                  <fieldset id="connection-dialogue-options" class="applied-dialogue-options">
                    <legend class="visually-hidden">対話の補助</legend>
                    <label class="voice-auto-stop-row"><input id="learning-tools" type="checkbox" />学習資料の検索を許可する</label>
                  </fieldset>
                  <p class="persistent-memory-note">「資料を調べて：」に続けて質問できます。</p>
                  <label class="voice-auto-stop-row"><input id="living-deep" type="checkbox" disabled />相談に上位モデルを許可</label>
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
          <h3 class="settings-page-title">キャラクター</h3>
            <div class="advanced-content">
              <label class="microphone-select-row response-style-control" for="performance-motion-mode">動き
                <select id="performance-motion-mode">
                  <option value="system" selected>OSに合わせる</option>
                  <option value="normal">通常</option>
                  <option value="reduced">控えめ</option>
                </select>
              </label>
              <details class="inner-tool-panel state-section">
                <summary>しぐさを試す</summary>
                <p class="motion-note" role="status" hidden></p>
                <div class="state-grid">${stateButtons}</div>
              </details>

              <details class="inner-tool-panel">
                <summary>演技の強さ</summary>
                <div class="inner-tool-content performance-preview-controls">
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
                  <p class="motion-note" role="status" hidden></p>
                  <div class="performance-preview-actions">
                    <button id="performance-preview-play" class="secondary-button" type="button">再生</button>
                    <button id="performance-preview-reset" class="text-button" type="button" disabled>演技を自動に</button>
                  </div>
                </div>
              </details>

              <details class="inner-tool-panel">
                <summary>表情</summary>
                <div class="inner-tool-content">
                  <label class="visually-hidden" for="expression-select">表情を選択</label>
                  <select id="expression-select" disabled><option value="">モデル読み込み後に選択できます</option></select>
                  <div id="expression-level" hidden>
                    <div class="range-row">
                      <label for="expression-weight">強さ</label>
                      <output id="expression-weight-output" for="expression-weight">50%</output>
                    </div>
                    <input id="expression-weight" type="range" min="0" max="1" step="0.01" value="0.5" />
                    <button id="expression-reset" class="text-button" type="button">表情を自動に</button>
                  </div>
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

              <details class="inner-tool-panel" id="character-model">
                <summary>モデルを変更</summary>
                <div class="inner-tool-content model-section">
                  <strong id="model-status" class="model-badge" data-status="empty">モデル確認中</strong>
                  <button class="file-button" type="button" data-pick-model>
                    ${icon("upload")} VRMファイルを選ぶ
                  </button>
                  <input id="model-file" type="file" accept=".vrm,model/gltf-binary" hidden />
                  <p class="settings-status-message">最大200MB。この端末内でのみ表示します。</p>
                  <button id="default-model-button" class="text-button" type="button">既定のモデルに戻す</button>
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
          </section>
        </div>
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
