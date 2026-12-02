// The render-quantum guard remains active when JS timers are delayed or audio resumes after sleep.
declare abstract class AudioWorkletProcessor {
  readonly port: MessagePort;
  abstract process(inputs: Float32Array[][], outputs: Float32Array[][]): boolean;
}
declare function registerProcessor(name: string, constructor: typeof AudioWorkletProcessor): void;

class CoreSpeechGate extends AudioWorkletProcessor {
  private expires = 0;
  private previous = 0;
  private ended = false;

  public constructor() {
    super();
    this.port.onmessage = (event: MessageEvent<unknown>) => {
      const deadline = event.data;
      if (!this.ended && Number.isSafeInteger(deadline) && typeof deadline === "number"
          && deadline > this.previous && deadline - Date.now() <= 15_000) {
        this.expires = deadline;
      }
    };
  }

  public process(inputs: Float32Array[][], outputs: Float32Array[][]): boolean {
    const now = Date.now();
    if (this.ended || (this.expires !== 0 && (now >= this.expires || now < this.previous - 50))) {
      if (!this.ended) this.port.postMessage("closed");
      this.ended = true;
      return false;
    }
    this.previous = Math.max(this.previous, now);
    if (this.expires !== 0) {
      const input = inputs[0]?.[0];
      if (input) outputs[0]?.[0]?.set(input);
    }
    return true;
  }
}
registerProcessor("core-speech-gate", CoreSpeechGate);
