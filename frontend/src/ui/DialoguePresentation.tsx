import { useLayoutEffect, useRef, useState } from "react";
import { createPortal, flushSync } from "react-dom";
import { createRoot, type Root } from "react-dom/client";
import type { DialogueRole } from "../dialogue/types";
import { icon } from "./icons";
import { createCaptionFlow, watchCaption } from "./captionFlow";

interface Line {
  readonly id: number;
  readonly role: DialogueRole;
  readonly text: string;
  readonly initiative?: boolean;
}

const HISTORY_LIMIT = 20;

// History is modal. Expose only the currently available stop actions inside it,
// never a second send, microphone start, or replay path.
export const DIALOGUE_STOPS = [
  { key: "speech", label: "音声を停止", selector: '#speech-control[data-action="stop"]' },
  { key: "reply", label: "応答を停止", selector: '#dialogue-submit[data-mode="cancel"]' },
  { key: "recording", label: "録音を停止", selector: '#voice-input-control[data-action="stop"]' },
  { key: "dictation", label: "音声入力をキャンセル", selector: '#voice-input-control[data-action="cancel"]' },
] as const;

/** Connects the existing dialogue callbacks to the React-owned presentation. */
export class DialoguePresentation {
  private readonly root: Root;
  private readonly historyTool: HTMLElement | null;
  private readonly historyOverlay: HTMLElement | null;
  private lines: readonly Line[] = [];
  private partial: Line | null = null;
  private nextId = 0;
  private speaker = "しずく";
  private busy = false;
  private canReset = false;

  public constructor(container: HTMLElement, private readonly onReset: () => boolean) {
    this.root = createRoot(container);
    const shell = container.closest(".app-shell");
    this.historyTool = shell?.querySelector<HTMLElement>("#room-history-tool") ?? null;
    this.historyOverlay = shell?.querySelector<HTMLElement>("#room-history-overlay") ?? null;
    this.render();
  }

  public append(role: DialogueRole, text: string): void {
    this.remember({ id: this.nextId++, role, text });
    this.render();
  }

  // Delivery (not planning) adds the line. LivingControls owns its time on screen.
  public appendInitiative(text: string): void {
    this.remember({ id: this.nextId++, role: "assistant", text, initiative: true });
    this.render();
  }

  public stream(text: string): void {
    const firstChunk = this.partial === null;
    this.partial = { id: this.partial?.id ?? this.nextId++, role: "assistant", text };
    // Commit the start of the provisional line before the dialogue controller starts speech.
    if (firstChunk) flushSync(() => this.render());
    else this.render();
  }

  public complete(text: string): void {
    this.remember({ id: this.partial?.id ?? this.nextId++, role: "assistant", text });
    this.partial = null;
    this.render();
  }

  public discard(): void {
    if (!this.partial) return;
    this.partial = null;
    this.render();
  }

  public restoreRejectedUserLine(text: string): void {
    const last = this.lines.at(-1);
    if (last?.role !== "user" || last.text !== text) return;
    this.lines = this.lines.slice(0, -1);
    this.render();
  }

  public reset(): void {
    this.lines = [];
    this.partial = null;
    this.render();
  }

  public setSpeaker(speaker: string): void {
    this.speaker = speaker;
    this.render();
  }

  public setBusy(busy: boolean): void {
    this.busy = busy;
    this.render();
  }

  public setCanReset(value: boolean): void {
    if (this.canReset === value) return;
    this.canReset = value;
    this.render();
  }

  public dispose(): void { this.root.unmount(); }

  private remember(line: Line): void {
    this.lines = [...this.lines, line].slice(-HISTORY_LIMIT);
  }

  private render(): void {
    this.root.render(<DialogueScene lines={this.lines} partial={this.partial} speaker={this.speaker} busy={this.busy}
      canReset={this.canReset} onReset={this.onReset} historyTool={this.historyTool} historyOverlay={this.historyOverlay} />);
  }
}

interface SceneProps {
  readonly lines: readonly Line[];
  readonly partial: Line | null;
  readonly speaker: string;
  readonly busy: boolean;
  readonly canReset: boolean;
  readonly onReset: () => boolean;
  readonly historyTool: HTMLElement | null;
  readonly historyOverlay: HTMLElement | null;
}

function DialogueScene({ lines, partial, speaker, busy, canReset, onReset, historyTool, historyOverlay }: SceneProps) {
  const [reading, setReading] = useState(false);
  const history = useRef<HTMLDialogElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const historyButton = useRef<HTMLButtonElement>(null);
  const historyClose = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const followEnd = useRef(false);
  const lastReply = lines.findLast((line) => line.role === "assistant");
  const waiting = busy && !partial && lines.at(-1)?.role !== "assistant";
  const current = partial ?? (waiting || lastReply?.initiative ? undefined : lastReply);
  const displayed = partial ? [...lines, partial] : lines;

  useLayoutEffect(() => {
    // A cancelled provisional answer must not turn into a page containing
    // only the user's prompt, or the previous assistant's answer.
    if (reading && lines.at(-1)?.role === "user" && !partial) history.current?.close();
    const transcript = log.current;
    if (history.current?.open && transcript && followEnd.current) transcript.scrollTop = transcript.scrollHeight;
  }, [lines, partial, reading]);

  function openHistory(button: HTMLButtonElement, readCurrent = false) {
    if (!history.current || history.current.open) return;
    opener.current = button;
    flushSync(() => setReading(readCurrent));
    history.current.showModal();
    const transcript = log.current;
    if (!transcript) return;
    // Opening a clipped reply starts at its beginning, with keyboard scrolling
    // available immediately. Opening the log instead follows the conversation.
    (readCurrent ? transcript : historyClose.current)?.focus({ preventScroll: true });
    followEnd.current = !readCurrent;
    transcript.scrollTop = readCurrent ? 0 : transcript.scrollHeight;
  }

  function stopFromHistory(selector: typeof DIALOGUE_STOPS[number]["selector"]) {
    const dialog = history.current;
    if (!dialog?.open) return;
    // Re-read the controller's state at activation. The original control could
    // already have switched from cancel to send, or from stop to replay.
    const control = dialog.closest(".app-shell")?.querySelector<HTMLButtonElement>(selector);
    if (!control || control.hidden || control.disabled) return;
    control.click();
    log.current?.focus({ preventScroll: true });
  }

  function restoreFocus() {
    if (history.current?.open) return;
    setReading(false);
    const target = opener.current?.isConnected ? opener.current : historyButton.current;
    // Native dialogs restore focus before the queued close event. Only
    // supply a fallback if focus was lost, not after the user started typing.
    const active = document.activeElement;
    if (!active || active === document.body || history.current?.contains(active)) {
      target?.focus({ preventScroll: true });
    }
    opener.current = null;
  }

  const historyAction = <button id="history-open" ref={historyButton} type="button" className="quiet-button"
    aria-label="会話履歴を開く" data-room-hint="below" aria-haspopup="dialog" aria-controls="history-dialog"
    onClick={(event) => openHistory(event.currentTarget)}>
    <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon("history") }} />
  </button>;
  const historyPanel = (
    <dialog id="history-dialog" data-reading={reading || undefined} className="history-dialog" aria-labelledby="history-title"
      closedby="any" ref={history} onClose={restoreFocus}>
      <header>
        <h2 id="history-title">{reading ? speaker : "会話履歴"}</h2>
        <button id="conversation-reset" className="quiet-button" disabled={!canReset} type="button"
          onClick={() => { if (onReset()) history.current?.close(); }}>
          <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon("newConversation") }} />
          新しい会話
        </button>
        <button id="history-close" className="icon-button" type="button" aria-label="履歴を閉じる" ref={historyClose}
          onClick={() => history.current?.close()}>
          <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon("close") }} />
        </button>
      </header>
      <div id="dialogue-log" className="dialogue-log" role="region" aria-label="会話履歴" aria-busy={busy}
        ref={log} tabIndex={0} onScroll={({ currentTarget }) => {
          followEnd.current = currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight <= 4;
        }}>
        {!displayed.length && <p className="history-empty">会話はまだありません。</p>}
        {(reading ? displayed.slice(displayed.at(-2)?.role === "user" ? -2 : -1) : displayed).map((line) => <article key={line.id}
          className={`dialogue-message is-${line.role}${line === partial ? " is-streaming" : ""}`}
          aria-hidden={line === partial ? true : undefined} data-streaming-assistant={line === partial ? "true" : undefined}>
          <span>{line.role === "user" ? "あなた" : speaker}</span>
          <p>{line.text}</p>
        </article>)}
      </div>
      <footer className="history-actions">
        {DIALOGUE_STOPS.map(({ key, label, selector }) => <button className="quiet-button" type="button"
          data-history-stop={key} key={key} onClick={() => stopFromHistory(selector)}>
          <span aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon("stop") }} />{label}
        </button>)}
      </footer>
    </dialog>
  );
  return <>
    <CurrentUtterance line={current} speaker={speaker} busy={waiting} provisional={partial !== null}
      onRead={(button) => openHistory(button, true)} />
    {historyTool ? createPortal(historyAction, historyTool) : historyAction}
    <div className="visually-hidden" role="status" aria-atomic="true">{lastReply && !lastReply.initiative && <span key={lastReply.id}>{speaker}：{lastReply.text}</span>}</div>
    {/* History is available before a caption exists or after starting a new conversation. */}
    {historyOverlay ? createPortal(historyPanel, historyOverlay) : historyPanel}
  </>;
}

interface UtteranceProps {
  readonly line: Line | undefined;
  readonly speaker: string;
  readonly busy: boolean;
  readonly provisional: boolean;
  readonly onRead: (button: HTMLButtonElement) => void;
}

function CurrentUtterance({ line, speaker, busy, provisional, onRead }: UtteranceProps) {
  const body = useRef<HTMLParagraphElement>(null);
  const flow = useRef<{ id: number; layout: ReturnType<typeof createCaptionFlow> } | null>(null);
  const [clipped, setClipped] = useState(false);

  useLayoutEffect(() => {
    const paragraph = body.current;
    if (!paragraph || !line) return;
    if (flow.current?.id !== line.id) flow.current = { id: line.id, layout: createCaptionFlow() };
    const measure = () => setClipped(paragraph.scrollHeight > paragraph.clientHeight + 1);
    paragraph.textContent = line?.text ?? "";
    // A short caption is intrinsically sized. Measuring that size and then
    // adding breaks would shrink it repeatedly on every ResizeObserver pass.
    return watchCaption(paragraph, !paragraph.closest("[data-brief]"), measure, flow.current.layout);
  }, [line, provisional]);

  const brief = line && !provisional && line.text.length <= 8 && !line.text.includes("\n");
  return <section id="current-utterance" className="scene-utterance" data-empty={line ? undefined : "true"}
    data-brief={brief || undefined}>
    {line ? <>
      <div aria-hidden={provisional || undefined}>
        <span className="scene-speaker">{speaker}</span>
        <p ref={body} />
      </div>
      {clipped && <button id="read-reply" type="button" aria-label="全文を読む" aria-haspopup="dialog"
        onClick={(event) => onRead(event.currentTarget)}><span aria-hidden="true" dangerouslySetInnerHTML={{ __html: icon("bookmark") }} />全文</button>}
    </> : busy && <span className="caption-wait" role="status">考え中…</span>}
  </section>;
}
