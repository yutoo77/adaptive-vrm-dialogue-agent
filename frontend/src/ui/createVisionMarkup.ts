import { icon } from "./icons";
import "./visionRenewal.css";

const sourceIcon = (paths: string): string =>
  `<svg class="ui-icon" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${paths}</svg>`;

export function createVisionMarkup(): string {
  return `
    <dialog id="vision-dialog" class="settings-dialog vision-dialog vision-sheet" aria-labelledby="vision-title">
      <header class="settings-header">
        <h2 id="vision-title">しずくに見せる</h2>
        <button id="vision-clear" class="vision-subtle vision-remove" type="button" hidden disabled>外す</button>
        <button id="vision-close" class="quiet-button vision-close" type="button" aria-label="閉じる" autofocus>${icon("close")}</button>
      </header>
      <div class="vision-body">
        <div id="vision-camera-live-host"></div>

        <section id="vision-current" class="vision-current" aria-labelledby="vision-current-source" hidden>
          <div class="vision-reference">
            <img id="vision-preview" alt="共有する画像" hidden />
            <div class="vision-identity">
              <span id="vision-current-source"></span>
              <button id="vision-open-reader" class="vision-subtle" type="button" hidden>
                ${sourceIcon('<path d="M9 4H4v5m11-5h5v5m0 6v5h-5m-6 0H4v-5"/>')}資料を見る
              </button>
            </div>
            <button id="vision-observe" class="vision-primary" type="button" aria-describedby="vision-status" disabled>端末で画像を読み取る</button>
          </div>
          <section id="vision-question" hidden>
            <p id="vision-question-use"></p>
            <div class="vision-action-row">
              <button id="vision-question-skip" class="vision-subtle" type="button">画像なしで送る</button>
              <button id="vision-question-confirm" class="vision-primary" type="button" aria-describedby="vision-question-use"></button>
            </div>
          </section>
          <button id="vision-cancel-observe" class="vision-secondary" type="button" hidden>読み取りを中止</button>
        </section>
        <p id="vision-status" class="vision-note vision-status" role="status" tabindex="-1"></p>
        <details id="vision-scope" class="vision-disclosure" hidden>
          <summary>会話で使う説明を確認</summary>
          <p id="vision-scope-summary" class="vision-note"></p>
          <ul id="vision-scope-items"></ul>
          <p class="vision-note">質問に応じて、見る位置や直前の質問とのつながりも伝えます。画像は含みません。</p>
        </details>
        <section id="vision-target" class="vision-target" aria-label="しずくと見ている対象" hidden>
          <label id="vision-focus-row" class="vision-field" hidden>
            <span>一緒に見るもの</span><select id="vision-focus"></select>
          </label>
          <div id="vision-conversation" hidden>
            <p id="vision-use-note" class="vision-note"></p>
            <div class="vision-action-row">
              <button type="button" class="vision-subtle" id="vision-decline-use">今は使わない</button>
              <button id="vision-chat-return" class="vision-primary" type="button" aria-describedby="vision-use-note" hidden><span></span></button>
            </div>
          </div>
        </section>
        <section id="vision-decision-review" class="vision-decision-review" aria-label="一緒に選んだ記録" hidden>
          <button id="vision-decision-toggle" class="vision-subtle" type="button" aria-controls="vision-decision-form" aria-expanded="false">
            ${icon("memory")}<span>選んだ理由を自分で記録</span>
          </button>
          <form id="vision-decision-form" aria-label="一緒に選んだ記録" hidden autocomplete="off">
            <label class="vision-field">話題<input id="vision-decision-topic" type="text" required /></label>
            <label class="vision-field">選んだもの<input id="vision-decision-choice" type="text" required /></label>
            <label class="vision-field">選んだ理由<textarea id="vision-decision-reason" rows="2" required></textarea></label>
            <details class="vision-quote">
              <summary>このときの発言</summary>
              <blockquote id="vision-decision-quote" aria-label="このときのあなたの発言" hidden></blockquote>
            </details>
            <p class="vision-note">入力した内容だけを記憶します。画像は保存しません。</p>
            <div class="vision-action-row">
              <button id="vision-decision-save" class="vision-primary" type="submit">記憶する</button>
              <button id="vision-decision-cancel" class="vision-subtle" type="button">キャンセル</button>
            </div>
          </form>
          <p id="vision-decision-status" class="vision-note" role="status" tabindex="-1"></p>
        </section>
        <details id="vision-permissions" class="vision-permissions vision-disclosure" hidden>
          <summary><span id="vision-options-label"></span></summary>
          <div id="vision-openai-row" class="vision-permission" hidden>
            <label class="voice-auto-stop-row">
              <span>
                <span id="vision-use-label">説明を会話に使う</span>
                <span id="vision-description-note" class="vision-note"></span>
              </span>
              <input type="checkbox" id="vision-openai-consent" aria-labelledby="vision-use-label" aria-describedby="vision-description-note" />
            </label>
          </div>
          <div id="vision-owner-text-memory-row" class="vision-permission" hidden>
            <label class="voice-auto-stop-row">
              <span>
                <span id="vision-owner-text-label">発言から覚える</span>
                <span id="vision-owner-text-memory-note" class="vision-note">自分の発言だけをOpenAIで整理</span>
              </span>
              <input type="checkbox" id="vision-owner-text-memory-consent" aria-labelledby="vision-owner-text-label" aria-describedby="vision-owner-text-memory-note vision-owner-text-mode" />
            </label>
            <p id="vision-owner-text-mode" class="vision-note"></p>
          </div>
          <details id="vision-external-row" class="vision-permission" hidden>
            <summary>画像をOpenAIで読み取る</summary>
            <label class="voice-auto-stop-row">
              <span id="vision-external-label">この画像を一度だけOpenAIに送る</span>
              <input type="checkbox" id="vision-external-consent" aria-labelledby="vision-external-label" aria-describedby="vision-external-note" />
            </label>
            <p id="vision-external-note" class="vision-note">縮小した画像を送ります。料金がかかる場合があり、送信後は取り消せません。</p>
            <button id="vision-external-observe" class="vision-secondary" type="button" aria-describedby="vision-external-note" disabled>送信して読み取る</button>
          </details>
        </details>
        <p id="vision-owner-text-memory-status" class="vision-note" role="status"></p>
        <details class="vision-sources" open>
          <summary id="vision-replace-title" hidden>別のものを見せる</summary>
          <div class="vision-source-grid">
            <button id="vision-pick-file" type="button" aria-label="画像を選ぶ">${icon("picture")}<span>画像</span></button>
            <input id="vision-file" type="file" accept="image/jpeg,image/png,image/webp" hidden />
            <button id="vision-display" type="button" aria-label="画面を1枚選ぶ">
              ${sourceIcon('<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>')}<span>画面を1枚</span>
            </button>
            <button id="vision-camera-start" type="button" data-camera-start aria-label="カメラを使う" aria-describedby="vision-source-note">
              ${sourceIcon('<path d="M3 7a2 2 0 0 1 2-2h3l2-2h4l2 2h3a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><circle cx="12" cy="12" r="3.5"/>')}<span>カメラ</span>
            </button>
          </div>
          <p id="vision-source-note" class="vision-note"><span>選ぶだけでは送信しません。</span>カメラ映像は端末内のみ。</p>
          <div class="vision-tools">
            <div id="character-camera-panel"></div>
            <details id="vision-performance" class="vision-disclosure">
              <summary>しぐさの設定</summary>
              <label class="voice-auto-stop-row"><input type="checkbox" id="expressive-motion" />しぐさを豊かに</label>
              <section class="stagecraft-controls" id="stagecraft-controls" hidden>
                <label class="vision-field">演技
                  <select id="stagecraft-version"><option value="stage">新しい演技</option><option value="legacy">前回の演技</option></select>
                </label>
                <div class="vision-action-row">
                  <select id="stagecraft-preview-choice" aria-label="試す演技"></select>
                  <button id="stagecraft-preview" class="vision-secondary" type="button">試す</button>
                </div>
                <p id="stagecraft-preview-status" class="vision-note" role="status"></p>
              </section>
              <p id="motion-preference" class="vision-note" hidden></p>
            </details>
          </div>
        </details>
      </div>
    </dialog>
  `;
}
