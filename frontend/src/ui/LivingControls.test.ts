import { afterEach, expect, it, vi } from "vitest";
import { LivingControls } from "./LivingControls";

class ElementStub extends EventTarget {
  checked = false;
  disabled = false;
  hidden = false;
  value = "";
  textContent = "";
  attributes = new Set<string>();
  setAttribute(key: string) { this.attributes.add(key); }
  removeAttribute(key: string) { this.attributes.delete(key); }
  contains() { return false; }
  after() {}
  getBoundingClientRect() { return { width: 32, height: 32, top: 1, bottom: 33, left: 1, right: 33 }; }
}

const preview = "そういえば、あの本、もう読み終わった？";
const offer = {
  action: "suggest", reason: "everyday", label: "ひとこと",
  presentation: "visible", display_offer: "a".repeat(32), preview,
} as const;

function setup(receipt = () => Promise.resolve(new Response(null, { status: 204 }))) {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(2026, 0, 8, 12));
  const fields = new Map<string, ElementStub>();
  const get = (selector: string) => {
    if (!fields.has(selector)) fields.set(selector, new ElementStub());
    return fields.get(selector)!;
  };
  get("#living-initiative").checked = true;
  get("#living-quiet-start").value = "22:00";
  get("#living-quiet-end").value = "07:00";
  const caption = new ElementStub();
  const storage = { getItem: () => null, setItem: vi.fn() };
  vi.stubGlobal("localStorage", storage);
  vi.stubGlobal("sessionStorage", storage);
  vi.stubGlobal("window", { innerWidth: 390, innerHeight: 844 });
  vi.stubGlobal("document", { hasFocus: () => true, querySelector: () => null, createElement: () => caption });
  vi.stubGlobal("requestAnimationFrame", (fn: () => void) => setTimeout(fn, 16));
  vi.stubGlobal("cancelAnimationFrame", clearTimeout);
  const heard = vi.fn(receipt);
  vi.stubGlobal("fetch", (route: string) => {
    if (route.endsWith("/heard")) return heard();
    if (route.endsWith("/claim")) return Promise.resolve(Response.json({
      text: preview, delivery_token: "c".repeat(32),
    }));
    throw new Error(route);
  });
  const voice = {
    canPlay: () => true, isPlaying: vi.fn(() => false), play: vi.fn(), stop: vi.fn(), onDelivered: vi.fn(),
  };
  const living = new LivingControls({ querySelector: get } as unknown as HTMLElement, () => false, voice);
  return {
    living, heard, voice, caption, storage, panel: get("#living-offer"), input: get("#dialogue-input"),
    keep: get("#living-keep-visible"), speak: get("#living-speak"), use: get("#living-offer-use"),
  };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("retires the painted line, not the conversation; speech is not counted twice", async () => {
  const { living, panel, heard, voice, speak } = setup();
  speak.checked = true;
  living.setCanShow(true, true);
  living.receive({ ...offer, speech_offer: "b".repeat(32) }, "s");
  await vi.advanceTimersByTimeAsync(16);
  expect(heard).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(16);
  expect(voice.onDelivered).toHaveBeenCalledWith(preview);
  voice.isPlaying.mockReturnValue(true);
  await vi.advanceTimersByTimeAsync(14_000);
  expect(panel.hidden).toBe(false);
  expect(voice.play).toHaveBeenCalledOnce();
  voice.play.mock.calls[0]![3]();
  voice.isPlaying.mockReturnValue(false);
  living.setCanShow(true, true);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(heard).toHaveBeenCalledTimes(2);
  expect(voice.onDelivered).toHaveBeenCalledOnce();
  expect(panel.attributes.has("data-retiring")).toBe(true);
  await vi.advanceTimersByTimeAsync(800);
  expect(panel.hidden).toBe(true);
});

it("adds an audio-only line only on completed playback and an accepted receipt", async () => {
  const { living, panel, voice, speak, heard } = setup();
  speak.checked = true;
  living.setCanShow(true, true);
  living.receive({
    action: "suggest", reason: "everyday", presentation: "visible", label: "ひとこと",
    speech_offer: "b".repeat(32), verify_display: true,
  }, "s");
  await vi.advanceTimersByTimeAsync(1500);
  expect(panel.hidden).toBe(true);
  expect(heard).not.toHaveBeenCalled();
  expect(voice.onDelivered).not.toHaveBeenCalled();
  voice.play.mock.calls[0]![3]();
  await vi.advanceTimersByTimeAsync(0);
  expect(heard).toHaveBeenCalledOnce();
  expect(voice.onDelivered).toHaveBeenCalledWith(preview);
});

it("turns a delivered line into a passive caption for a draft, even during the fade", async () => {
  const { living, panel, input, use, caption, heard } = setup();
  living.receive(offer, "s");
  await vi.advanceTimersByTimeAsync(10_100);
  input.dispatchEvent(new Event("compositionstart"));
  input.value = "途中まで";
  input.dispatchEvent(new Event("compositionend"));
  await vi.advanceTimersByTimeAsync(125_000);
  expect(panel.attributes.has("data-retiring")).toBe(false);
  expect(use.hidden).toBe(true);
  expect(caption.textContent).toBe(preview);
  expect(input.value).toBe("途中まで");
  input.value = "";
  input.dispatchEvent(new Event("input"));
  await vi.advanceTimersByTimeAsync(11_000);
  expect(panel.hidden).toBe(true);
  expect(heard).toHaveBeenCalledOnce();
});

it("keeps the subtitle past the offer lifetime without leaving an action enabled", async () => {
  const { living, panel, keep, storage, use, caption } = setup();
  keep.checked = true;
  keep.dispatchEvent(new Event("change"));
  expect(storage.setItem).toHaveBeenCalledWith(expect.any(String), expect.stringContaining('"keepVisible":true'));
  living.receive(offer, "s");
  await vi.advanceTimersByTimeAsync(125_000);
  expect(panel.hidden).toBe(false);
  expect(use.hidden).toBe(true);
  expect(caption.textContent).toBe(preview);
  living.clear();
  expect(caption.textContent).toBe("");
  expect(panel.hidden).toBe(true);
});

it("ignores unpainted, unaccepted and late receipts after a session boundary", async () => {
  let release!: (result: Response) => void;
  const { living, voice, heard } = setup(() => new Promise<Response>((resolve) => { release = resolve; }));
  living.receive(offer, "s");
  living.clear();
  await vi.advanceTimersByTimeAsync(50);
  expect(heard).not.toHaveBeenCalled();
  living.receive(offer, "s");
  await vi.advanceTimersByTimeAsync(50);
  release(new Response(null, { status: 409 }));
  await vi.advanceTimersByTimeAsync(0);
  expect(voice.onDelivered).not.toHaveBeenCalled();
  living.receive({ ...offer }, "s");
  await vi.advanceTimersByTimeAsync(50);
  living.clear();
  release(new Response(null, { status: 204 }));
  await vi.advanceTimersByTimeAsync(0);
  expect(voice.onDelivered).not.toHaveBeenCalled();
});
