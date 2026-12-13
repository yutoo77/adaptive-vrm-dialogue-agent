import { icon } from "./icons";

const MODES = {
  auto: { label: "自動で覚える", summary: "自動", note: "会話から、一件ずつ確認せずにこの端末に保存します。" },
  suggest: { label: "候補から選ぶ", summary: "候補から選ぶ", note: "会話に出た候補のうち、選んだものを保存します。" },
  manual: { label: "自分で登録する", summary: "手動", note: "「覚えて：」に続けて伝えるか、記憶の一覧から追加できます。" },
} as const;
type Mode = keyof typeof MODES;
const keys = Object.keys(MODES) as Mode[];

interface ModeFlags {
  readonly use: boolean;
  readonly auto: boolean;
  readonly suggest: boolean;
}

// Keep the stored fallback intact: a paused auto writer does not suppress suggestions.
// Only deliberately choosing a non-automatic mode replaces that fallback.
export function memoryMode(flags: ModeFlags) {
  const fallback = flags.suggest ? "suggest" : "manual";
  const selected: Mode = flags.auto ? "auto" : fallback;
  const paused = flags.auto && !flags.use;
  const note = paused
    ? (flags.suggest ? "今は候補から選べます。" : "今は自分で登録できます。") + "「会話で使う」で自動を再開します。"
    : flags.use ? MODES[selected].note : "「会話で使う」をオンにすると、自動も選べます。";
  return { selected, summary: paused ? "自動は休止中" : MODES[selected].summary, note } as const;
}

export function selectMemoryMode(flags: ModeFlags, choice: Mode): ModeFlags {
  if (choice === memoryMode(flags).selected || (choice === "auto" && !flags.use)) return flags;
  return choice === "auto" ? { ...flags, auto: true } : { ...flags, auto: false, suggest: choice === "suggest" };
}

export function memoryModeMarkup(): string {
  return `
    <input id="auto-learn-memory" type="checkbox" hidden />
    <input id="suggest-memory" type="checkbox" hidden />
    <button data-paper-go="mode" class="paper-row" type="button">
      覚え方<small id="memory-mode-summary"></small>${icon("next")}
    </button>
    <div data-paper-view="mode" data-heading="覚え方" hidden>
      <div role="group" aria-label="覚え方">
        ${keys.map(key => `<button type="button" class="paper-row" data-memory-mode="${key}" aria-pressed="false">
          ${MODES[key].label}<span hidden>${icon("check")}</span>
        </button>`).join("")}
      </div>
      <p id="applied-dialogue-note" class="persistent-memory-note" role="status"></p>
      <button data-paper-go="auto-memory-external" id="memory-mode-grant" class="paper-row" type="button">
        自動のときの外部送信<small></small>${icon("next")}
      </button>
    </div>`;
}

function controls(root: HTMLElement) {
  const input = (id: string) => root.querySelector<HTMLInputElement>("#" + id)!;
  const use = input("use-persistent-memory");
  const auto = input("auto-learn-memory");
  const suggest = input("suggest-memory");
  return { auto, suggest, flags: { use: use.checked, auto: auto.checked, suggest: suggest.checked } };
}

function button(root: HTMLElement, key: Mode) {
  return root.querySelector<HTMLButtonElement>(`[data-memory-mode="${key}"]`)!;
}

export function renderMemoryMode(root: HTMLElement, savedGrant: boolean): void {
  const { flags } = controls(root);
  const mode = memoryMode(flags);
  root.querySelector("#memory-mode-summary")!.textContent = mode.summary;
  const note = root.querySelector("#applied-dialogue-note")!;
  if (note.textContent !== mode.note) note.textContent = mode.note;
  root.querySelector("#memory-mode-grant small")!.textContent = savedGrant ? "許可中" : "";
  for (const key of keys) {
    const control = button(root, key);
    control.disabled = key === "auto" && !flags.use;
    control.setAttribute("aria-pressed", String(key === mode.selected));
    control.querySelector("span")!.hidden = key !== mode.selected;
  }
}

export function bindMemoryMode(root: HTMLElement, signal: AbortSignal): void {
  for (const key of keys) {
    button(root, key).addEventListener("click", () => {
      const { auto, suggest, flags } = controls(root);
      const next = selectMemoryMode(flags, key);
      if (flags === next) return;
      // Both flags belong to one local preference record. Publish once, never an
      // intermediate request or a change to a purpose-specific standing grant.
      auto.checked = next.auto;
      suggest.checked = next.suggest;
      const changed = flags.auto !== next.auto ? auto : suggest;
      changed.dispatchEvent(new Event("change", { bubbles: true }));
    }, { signal });
  }
}
