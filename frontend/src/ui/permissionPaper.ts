import { icon } from "./icons";
import "./permissionPaper.css";

const reflection = "experience-reflection-automatic-external";
const initiative = "living-model-initiative";
const standing = {
  "auto-memory-external": {
    name: "記憶の整理", key: "semantic-memory",
    text: "あなたの発言、照合する記憶、仮説の根拠となる発言の抜粋を送り、覚える内容を整理します。共有資料は別の許可が必要です。",
  },
  "shared-experience-dialogue-external": {
    name: "過去の共同体験", key: "shared-experience-dialogue",
    text: "通常・上位モデルの返答に、共有したものに関する記憶の必要な部分だけを送ります。この許可で元の画像・音声・会話履歴は送りません。",
  },
  "auto-adaptation-external": {
    name: "希望と感想の整理", key: "semantic-adaptation",
    text: "接し方の調整に関わる発言を送ります。感想から学ぶときは、届いた説明や話す速さなどの要点も送ります。画像・音声は送りません。",
  },
};
const titles: Record<string, string> = {
  ...Object.fromEntries(Object.entries(standing).map(([key, value]) => [key, value.name])),
  [reflection]: "振り返りの候補", [initiative]: "声かけの判断",
};

export function permissionLink(id: keyof typeof standing | typeof reflection | typeof initiative, name: string): string {
  return `<button type="button" class="paper-row" data-grant="${id}" data-paper-go="${id}">
    ${icon("shield")}${name}<small>確認中</small>${icon("next")}</button>`;
}

function leaf(id: string, content: string): string {
  return `<section data-paper-view="${id}" data-heading="${titles[id]}" aria-label="${titles[id]}" class="permission-leaf settings-page" hidden>
    <p class="grant-destination" tabindex="-1">OpenAI<span data-current></span></p>${content}</section>`;
}

// Both entrances point to the very same input. Navigation cannot grant consent.
export function permissionsMarkup(): string {
  return `<section id="settings-privacy" class="settings-page" tabindex="-1" hidden aria-label="外部送信">
    <button type="button" class="paper-row" data-purpose="dialogue-provider" data-paper-go="connection">通常の会話の送信先<small>確認中</small>${icon("next")}</button>
    <div class="transfers">
      <h3 class="purpose-destination">OpenAI への個別の許可</h3>
      <p class="paper-note" id="permission-issue" role="status" hidden></p>
      <section data-group="yes" hidden><h3>許可中</h3></section>
      <section data-group="no" hidden><h3>未許可</h3></section>
      <section data-group="unknown"><h3>確認中</h3>
        ${Object.entries(titles).map(([id, name]) => `<button type="button" class="paper-row" data-purpose="${id}" data-paper-go="${id}">${name}<small class="visually-hidden"></small><span data-qualifier></span>${icon("next")}</button>`).join("")}
      </section>
    </div>
    <p class="paper-note">資料の送信は共有時に設定できます。</p>
  </section>
  ${Object.entries(standing).map(([id, { key, text }]) => leaf(id, `
    <div class="grant-info">
      <p id="${key}-boundary">${text}</p>
      <p id="${key}-duration" class="paper-note">ここで取り消すまで有効（従量課金）</p>
    </div>
    <div class="grant-decision">
      <p id="${key}-consent-note" class="paper-note" role="status"></p>
      <label class="grant-action"><input id="${id}" type="checkbox" aria-label="${titles[id]}の外部送信を許可" disabled aria-describedby="${key}-boundary ${key}-duration ${key}-consent-note" /><span>許可する</span></label>
      <button type="button" data-recovery hidden>許可状況を確認</button>
    </div>
    ${key === "shared-experience-dialogue" ? "" : `<button id="${key}-status" class="text-button" type="button" hidden>処理状況を確認</button>
    <p id="${key}-note" class="paper-note" role="status"></p>`}
  `)).join("")}
  ${leaf(reflection, `
    <p id="experience-reflection-privacy">候補を作るため、あなたの発言（最大10件・合計4,000字）、動作タグと関連する記憶を送ります。しずくの返答は別途選んだ場合のみ。画像や録音は送りません。</p>
    <p class="paper-note">この会話の振り返り用です。手動と自動で別々に許可・撤回できます。従量課金の対象です。</p>
    <div id="reflection-permissions" hidden>
      <label class="voice-auto-stop-row"><input id="experience-reflection-external" type="checkbox" aria-describedby="experience-reflection-privacy" />手動で振り返るとき</label>
      <label class="voice-auto-stop-row"><input id="${reflection}" type="checkbox" aria-describedby="experience-reflection-privacy" />自動で候補を作るとき</label>
    </div>
    <p data-why class="paper-note"></p>
    <button type="button" class="paper-row" data-paper-go="reflection-options">振り返りの設定${icon("next")}</button>`)}
  ${leaf(initiative, `
    <p id="living-model-privacy">声をかけるか判断するため、会話の一部を送ります。記憶を使う設定では関連する記憶も送る場合があります。</p>
    <p class="paper-note">再読み込みでオフになります。ここで取り消せます。従量課金の対象です。</p>
    <p class="paper-note" data-why></p>
    <section id="living-model-option" hidden>
      <label class="voice-auto-stop-row"><input id="${initiative}" type="checkbox" aria-describedby="living-model-privacy" aria-controls="initiative-idle-options" disabled />判断を許可する</label>
      <div id="initiative-idle-options">
        <label class="voice-auto-stop-row"><input id="living-idle-initiative" type="checkbox" aria-describedby="living-idle-note" disabled />会話が途切れたあとも声をかける</label>
        <p id="living-idle-note" class="paper-note">返答や読み上げのあと、操作がなければ判断します。</p>
      </div>
    </section>
    <button type="button" class="paper-row" data-paper-go="initiative">声かけの設定${icon("next")}</button>`)}`;
}

// Only regroup when membership changes; keep the same row and return focus target.
export function bindPermissions(root: HTMLElement, signal: AbortSignal): () => void {
  const get = (selector: string) => root.querySelector<HTMLElement>(selector)!;
  const input = (id: string) => root.querySelector<HTMLInputElement>("#" + id)!;
  const on = (id: string) => input(id).checked;
  const groups = ["yes", "no", "unknown"].map(key => get(`[data-group="${key}"]`));
  const render = () => {
    const manual = on("experience-reflection-external");
    const auto = on(reflection);
    const enabled = on("experience-reflection-enabled");
    get("#reflection-permissions").hidden = !enabled;
    get(`[data-paper-view="${reflection}"] [data-why]`).textContent = !enabled ? "この会話では振り返りを使っていません。"
      : !on("experience-reflection-automatic") ? "自動で候補を作る設定はオフです。"
      : input(reflection).disabled ? "自動の外部送信は今は使えません。" : "";
    const configured = !get("#living-model-option").hidden;
    get(`[data-paper-view="${initiative}"] [data-why]`).textContent = !configured ? "今の接続では使えません。"
      : !on("living-initiative") ? "声かけがオフです。" : "";
    const rows = Object.keys(titles).map(id => get(`[data-purpose="${id}"]`));
    const unavailable = rows.filter(row => row.dataset["availability"] === "unconfigured");
    const issue = get("#permission-issue");
    issue.hidden = unavailable.length < 2;
    issue.textContent = issue.hidden ? "" : unavailable.length === 3
      ? "今の接続では記憶・共同体験・接し方の外部処理は使えません。"
      : unavailable.map(row => titles[row.dataset["purpose"]!]).join("・") + "は今の接続では使えません。";
    const buckets: HTMLElement[][] = [[], [], []];
    for (const row of rows) {
      const id = row.dataset["purpose"]!;
      const session = id === reflection || id === initiative;
      const checked = id === reflection ? manual || auto : on(id);
      const state = session ? checked ? "granted" : "denied" : row.dataset["permission"];
      const allowed = session ? checked : row.dataset["allowed"] === "true";
      const problem = state === "error" || !state || state === "unknown";
      const group = problem || state === "changing" ? 2 : allowed ? 0 : 1;
      buckets[group]!.push(row);
      const unresolved = state === "error";
      const badge = unresolved ? (allowed ? "許可が残っています" : "要確認")
        : state === "changing" ? "更新中…" : problem ? "確認中" : allowed ? "許可中" : "未許可";
      const view = get(`[data-paper-view="${id}"]`);
      view.querySelector("[data-current]")!.textContent = badge;
      const decision = view.querySelector<HTMLElement>(".grant-decision");
      if (decision) {
        // Keep focus on the same controls. Only move the explanatory copy so
        // that reading order and keyboard order both put recovery first.
        const info = view.querySelector<HTMLElement>(".grant-info")!;
        if (unresolved !== view.hasAttribute("data-unresolved")) {
          view.toggleAttribute("data-unresolved", unresolved);
          if (unresolved) {
            decision.after(info);
            // A short screen may have scrolled to the old action. Restore
            // the destination and outcome, without moving another page.
            if (view.matches("[data-paper-active]") && view.closest("dialog[open]")) {
              get(".settings-body").scrollTop = 0;
            }
          } else decision.before(info);
        }
        const action = decision.querySelector(".grant-action span")!;
        action.parentElement!.hidden = problem && !allowed;
        action.textContent = allowed ? unresolved ? "もう一度取り消す" : "許可を取り消す" : "許可する";
        decision.querySelector<HTMLElement>("[data-recovery]")!.hidden = !unresolved || allowed;
      }
      const detail = id === reflection && allowed ? manual && auto ? "手動・自動" : manual ? "手動" : "自動"
        : id === initiative && !configured || unavailable.length === 1 && unavailable.includes(row) ? "利用不可"
        : allowed && (row.dataset["availability"] === "paused" || id === initiative && !get("#living-resume").hidden)
          ? "休止中" : "";
      row.querySelector("[data-qualifier]")!.textContent = unresolved ? "要確認" : group === 2 ? badge : detail;
      if (session) {
        row.querySelector("small")!.textContent = badge;
        get(`[data-grant="${id}"] small`).textContent = badge;
      }
    }
    groups.forEach((group, i) => {
      const entries = buckets[i]!;
      group.hidden = entries.length === 0;
      group.querySelector("h3")!.textContent = i === 2 ? "許可の確認" : i === 0 ? "許可中"
        : entries.length === rows.length ? "すべて未許可" : "未許可";
      entries.forEach((entry, j) => {
        if (group.children[j + 1] !== entry) group.insertBefore(entry, group.children[j + 1] ?? null);
      });
    });
  };
  root.addEventListener("consent-rendered", render, { signal });
  const observer = new MutationObserver(render);
  for (const node of [get("#living-model-option"), get("#living-resume"), input(reflection)]) {
    observer.observe(node, { attributeFilter: ["hidden", "disabled"] });
  }
  signal.addEventListener("abort", () => observer.disconnect(), { once: true });
  return render;
}
