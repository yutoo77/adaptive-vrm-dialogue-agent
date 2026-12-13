import { describe, expect, it, vi } from "vitest";
import { PresentationSpeechOutput } from "./PresentationSpeechOutput";

describe("turn-scoped speech presentation", () => {
  it("does not resurrect a suspended old turn when the page becomes visible again", () => {
    const output = { speak: vi.fn(), beginStreaming: vi.fn(), appendStreamingText: vi.fn(), appendStreamingCue: vi.fn(), completeStreaming: vi.fn(),
      stop: vi.fn(), toggle: vi.fn(), dispose: vi.fn(), discard: vi.fn() };
    let visible = true;
    const gate = new PresentationSpeechOutput(output, () => visible);
    gate.beginStreaming();
    gate.appendStreamingText("前の文。");
    gate.suspend();
    visible = false;
    gate.speak("遅れて届いた声");
    visible = true;
    const stage = { type: "stage_cue", segment_index: 0, text: "前の文。", direction: { intent: "empathy", intensity: .4 } } as const;
    gate.appendStreamingCue(stage);
    gate.completeStreaming("取消と競合した確定応答。");
    gate.speak("画面に戻っても古い発話はしない");
    expect(output.completeStreaming).not.toHaveBeenCalled();
    expect(output.appendStreamingCue).not.toHaveBeenCalled();
    expect(output.speak).not.toHaveBeenCalled();
    expect(output.stop).toHaveBeenCalledOnce();
    gate.toggle();
    expect(output.toggle).toHaveBeenCalledOnce();
    gate.beginTurn();
    gate.appendStreamingCue(stage);
    expect(output.appendStreamingCue).toHaveBeenCalledExactlyOnceWith(stage);
    gate.speak("新しい発話。");
    expect(output.speak).toHaveBeenCalledExactlyOnceWith("新しい発話。");
  });
});
