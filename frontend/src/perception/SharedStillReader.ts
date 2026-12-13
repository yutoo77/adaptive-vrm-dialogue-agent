import { projectedAttention } from "./sharedFocus";

type Region = "left" | "center" | "right" | null;
export type SharedPoint = { x: number; y: number; clientX: number; clientY: number };

function tool(label: string, path: string): string {
  return `aria-label="${label}" data-room-hint="above"><svg width="19" height="19" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
}

/** Purely local view of the current still. Opening / zooming never initiates analysis or grants consent. */
export class SharedStillReader {
  private readonly layer = document.createElement("div");
  private readonly tray: HTMLElement;
  private readonly desk: HTMLButtonElement;
  private readonly usage: HTMLElement;
  private readonly heading: HTMLElement;
  private readonly paper: HTMLElement;
  private readonly scroll: HTMLElement;
  private readonly fold: HTMLButtonElement;
  private readonly zoom: HTMLButtonElement;
  private readonly magnify: HTMLButtonElement;
  private readonly thumb: HTMLImageElement;
  private readonly large: HTMLImageElement;
  private readonly highlight = document.createElement("span");
  private gazeAt: SharedPoint | null = null;
  private pendingLayout = 0;
  private readonly layout = new ResizeObserver(() => {
    // Folding changes the caption's own line budget. Do not change observed
    // elements synchronously during a resize delivery (including font swaps).
    if (!this.pendingLayout) this.pendingLayout = requestAnimationFrame(() => {
      this.pendingLayout = 0;
      this.placeAboveConversation();
    });
  });
  private folded = true;
  private inspecting = false;
  private readonly composer: HTMLElement;
  private readonly caption: HTMLElement;
  private current: string | null = null;
  private readonly invalidateGaze: () => void;

  public constructor(private readonly workspace: HTMLElement, signal: AbortSignal,
    options: { manage: () => void; end: () => void; refocus: () => void; invalidateGaze: () => void }) {
    this.invalidateGaze = options.invalidateGaze;
    this.composer = workspace.querySelector<HTMLElement>(".composer")!;
    this.caption = workspace.querySelector<HTMLElement>(".caption-line")!;
    this.layer.className = "daylight-share";
    this.layer.innerHTML = `
      <div id="shared-desk" class="shared-desk" hidden>
        <button type="button" id="shared-desk-open" aria-label="机の資料を広げる" data-room-hint="above" aria-describedby="shared-desk-caption" aria-controls="shared-reader" aria-expanded="false" hidden>
          <span class="desk-paper"><img alt="" /></span>
        </button>
        <button type="button" id="shared-desk-manage" aria-haspopup="dialog" aria-controls="vision-dialog">
          <span id="shared-desk-caption"></span>
        </button>
        <button type="button" id="shared-desk-end">外す</button>
      </div>
      <section id="shared-reader" aria-labelledby="shared-reader-title" hidden>
        <h2 id="shared-reader-title" class="visually-hidden"></h2>
        <div class="reader-scroll" role="region" aria-label="資料の閲覧領域" tabindex="0">
          <span class="reader-sheet"><img alt="手元の資料" /></span></div>
        <footer>
          <button type="button" data-reader-manage aria-haspopup="dialog" aria-controls="vision-dialog"></button>
          <button type="button" id="shared-reader-zoom" aria-pressed="false" ${tool("大きく見る","M9 4H4v5m11-5h5v5M9 20H4v-5m11 5h5v-5")}</button>
          <button type="button" id="shared-reader-magnify" hidden aria-pressed="false" ${tool("原寸で見る","M15 15l6 6M17 10A7 7 0 1 1 3 10a7 7 0 1 1 14 0M7 10h6m-3-3v6")}</button>
          <button type="button" id="shared-reader-fold" ${tool("小さくして机に置く","M5 12h14")}</button>
          <button type="button" data-reader-end>外す</button>
        </footer>
      </section>`;
    const el = <T extends HTMLElement>(selector: string): T => this.layer.querySelector<T>(selector)!;
    this.tray = el(".shared-desk"); this.desk = el("#shared-desk-open");
    this.usage = el("#shared-desk-caption"); this.heading = el("#shared-reader-title");
    this.paper = el("#shared-reader"); this.scroll = el(".reader-scroll");
    this.fold = el("#shared-reader-fold"); this.zoom = el("#shared-reader-zoom");
    this.magnify = el("#shared-reader-magnify");
    this.thumb = el(".desk-paper img"); this.large = el(".reader-sheet img");
    this.thumb.addEventListener("load", () => this.placeAboveConversation(), { signal });
    this.highlight.className = "shared-focus";
    this.highlight.setAttribute("aria-hidden", "true");
    this.desk.addEventListener("click", () => this.expand(true), { signal });
    this.composer.addEventListener("focusin", () => {
      this.inspecting = false;
      this.placeAboveConversation();
    }, { signal });
    this.fold.addEventListener("click", () => {
      this.folded = true;
      this.placeAboveConversation();
      this.desk.focus();
    }, { signal });
    this.paper.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      this.fold.click();
    }, { signal });
    this.zoom.addEventListener("click", () => {
      this.setZoom(this.zoom.getAttribute("aria-pressed") !== "true");
      this.invalidateGaze();
    }, { signal });
    this.magnify.addEventListener("click", () => {
      this.setNaturalSize(this.magnify.getAttribute("aria-pressed") !== "true");
      this.invalidateGaze();
    }, { signal });
    this.large.addEventListener("click", () => {
      if (this.zoom.getAttribute("aria-pressed") === "true") this.magnify.click();
      else this.zoom.click();
    }, { signal });
    window.addEventListener("resize", () => {
      if (this.highlight.isConnected) this.invalidateGaze();
      this.placeAboveConversation();
    }, { signal });
    window.visualViewport?.addEventListener("resize", () => this.placeAboveConversation(), { signal });
    window.visualViewport?.addEventListener("scroll", () => this.placeAboveConversation(), { signal });
    // Returning to the partner is safer than leaving the eyes pointing at the previous pixel.
    this.scroll.addEventListener("scroll", () => {
      if (this.highlight.isConnected) options.invalidateGaze();
    }, { signal, passive: true });
    el("[data-reader-manage]").addEventListener("click", options.manage, { signal });
    el("#shared-desk-manage").addEventListener("click", options.manage, { signal });
    const end = (): void => { options.end(); options.refocus(); };
    el("[data-reader-end]").addEventListener("click", end, { signal });
    el("#shared-desk-end").addEventListener("click", end, { signal });
    this.workspace.append(this.layer);
    signal.addEventListener("abort", () => {
      this.update(null); this.layer.remove();
    }, { once: true });
  }

  public expand(inspect = false): void {
    if (!this.current) return;
    this.folded = false;
    this.inspecting = inspect;
    this.placeAboveConversation();
    (this.expanded ? this.fold : this.desk).focus({ preventScroll: true });
  }

  public get expanded(): boolean { return !this.paper.hidden; }

  public describe(source: string, allowed: boolean, visibility: "visible" | "unclear" | undefined,
    external: boolean, remoteRead: boolean, focus: string | null, ownerTextAllowed: boolean): void {
    const imageState = visibility === "unclear" ? "判別できません" : !allowed
      ? (visibility ? (remoteRead ? "OpenAIで読取済み" : "端末で読取済み") : "添付中")
      : external ? "説明を許可" : "共有中";
    // Reading locally does not mean all external permissions are off.
    const state = ownerTextAllowed && !allowed ? "発言整理" : imageState;
    this.usage.textContent = state;
    this.heading.textContent = allowed && !external && visibility === "visible"
      ? `${source}の説明を会話で使えます` : `${source} · ${state}`;
    const manage = this.paper.querySelector("button[data-reader-manage]")!;
    manage.textContent = allowed && !external && visibility === "visible" ? focus ?? "会話で使用" : state;
    manage.setAttribute("aria-label", `${manage.textContent}・画像の使い方と対象`);
    this.usage.parentElement!.setAttribute("aria-label", `${state}・共有の設定`);
    for (const button of [this.tray.querySelector("#shared-desk-end")!, this.paper.querySelector("[data-reader-end]")!]) {
      button.textContent = visibility ? "共有を終了" : "外す";
    }
  }

  public update(url: string | null): void {
    if (this.current === url) return;
    this.current = url;
    this.layout.disconnect();
    cancelAnimationFrame(this.pendingLayout);
    this.pendingLayout = 0;
    this.folded = true;
    this.inspecting = false;
    if (url) {
      this.layout.observe(this.workspace);
      this.layout.observe(this.composer);
      this.layout.observe(this.caption);
    }
    this.toggle(false);
    for (const image of [this.thumb, this.large]) {
      if (url) image.src = url;
      else image.removeAttribute("src");
    }
  }

  public hideGaze(): void {
    this.gazeAt = null;
    this.highlight.remove();
  }

  public showGaze(stage: HTMLElement, url: string, region: Region): SharedPoint | null {
    this.hideGaze();
    const image = this.large;
    if (this.paper.hidden || this.current !== url || image.currentSrc !== url || !image.naturalWidth) return null;
    const rect = image.getBoundingClientRect();
    // A folded, clipped or scrolled-out illustration is not a gaze target.
    const clip = this.scroll.getBoundingClientRect();
    const clientX = rect.left + rect.width * (region === "left" ? 1 / 6 : region === "right" ? 5 / 6 : .5);
    const clientY = rect.top + rect.height / 2;
    if (clientX < clip.left || clientX > clip.right || clientY < clip.top || clientY > clip.bottom) return null;
    const point = projectedAttention(rect, stage.getBoundingClientRect(), region);
    if (!point) return null;
    this.highlight.dataset["region"] = region ?? "image";
    image.parentElement?.append(this.highlight);
    this.gazeAt = { ...point, clientX, clientY };
    return this.gazeAt;
  }

  private toggle(expanded: boolean): void {
    if (this.highlight.isConnected) this.invalidateGaze();
    this.hideGaze();
    this.workspace.toggleAttribute("data-daylight-reader", expanded);
    this.tray.hidden = expanded || !this.current;
    this.desk.hidden = this.tray.hidden;
    this.desk.setAttribute("aria-expanded", String(expanded));
    this.paper.hidden = !expanded;
    this.setZoom(false);
  }

  // Reserve the real caption and input footprint, including multiline drafts, errors and replay.
  // On a wide desk an item beside (rather than over) the conversation can stay on the tabletop.
  private placeAboveConversation(): void {
    if (!this.current) return;
    const bounds = this.layer.getBoundingClientRect();
    if (!bounds.height) return;
    const viewport = window.visualViewport;
    const height = Math.min(bounds.height, viewport?.height ?? Infinity);
    const keyboard = viewport ? viewport.offsetTop + viewport.height : Infinity;
    const composer = this.composer.getBoundingClientRect();
    const caption = this.caption.getBoundingClientRect();
    const gap = height < 560 ? 8 : 16;
    const bottom = Math.min(composer.width ? composer.top : bounds.bottom, keyboard, bounds.bottom) - gap;
    const space = Math.floor(bottom - Math.max(bounds.top, caption.bottom) - gap);
    // An automatic collapse must not become a manual fold. Bring the sheet back
    // when the keyboard retreats, unless the user actually put it away.
    // In side-by-side reading mode the text can reach the bottom without
    // crossing the document. Don't collapse the reader on the next keystroke.
    const beside = this.expanded && this.zoom.getAttribute("aria-pressed") === "true"
      && this.paper.getBoundingClientRect().right <= caption.left;
    // A still with 96px for the image and 48px for the tools remains useful,
    // including above a long draft with a one-line recovery action.
    const small = height <= 560 || (!beside && space < 144);
    const expand = !this.folded && (!small || this.inspecting);
    if (expand !== this.expanded) {
      const focused = this.layer.contains(document.activeElement);
      this.toggle(expand);
      if (focused) (expand ? this.fold : this.desk).focus({ preventScroll: true });
    }
    this.layer.style.setProperty("--conversation-clearance", `${Math.ceil(bounds.bottom - bottom)}px`);
    this.layer.style.setProperty("--material-space", `${Math.max(0, space)}px`);
    // Drafts can shift a small sheet by more than its entire height.
    // Check the *current* highlighted region; a stale pixel is not an object id.
    if (this.gazeAt && this.highlight.isConnected) {
      const region = this.highlight.getBoundingClientRect();
      const clip = this.scroll.getBoundingClientRect();
      const x = region.left + region.width / 2;
      const y = region.top + region.height / 2;
      if (!region.width || !region.height || x < clip.left || x > clip.right || y < clip.top || y > clip.bottom) {
        this.invalidateGaze();
      }
    }
  }

  private setZoom(zoom: boolean): void {
    this.zoom.setAttribute("aria-pressed", String(zoom));
    this.workspace.toggleAttribute("data-room-wide", zoom);
    this.zoom.setAttribute("aria-label", zoom ? "元の配置" : "大きく見る");
    this.magnify.hidden = !zoom;
    this.setNaturalSize(false);
  }

  private setNaturalSize(zoom: boolean): void {
    this.magnify.setAttribute("aria-pressed", String(zoom));
    this.magnify.setAttribute("aria-label", zoom ? "全体を見る" : "原寸で見る");
    this.scroll.classList.toggle("is-zoomed", zoom);
    if (!zoom) this.scroll.scrollTo(0, 0);
  }
}
