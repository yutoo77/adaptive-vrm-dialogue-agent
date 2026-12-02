const SENTENCE_ENDINGS = new Set(["。", "！", "？", "!", "?", "\n"]);
const TRAILING_CLOSERS = new Set(["」", "』", "）", ")", "】", "]", "〉", "》", "”", "’"]);
const QUOTE_CLOSERS = new Map([
  ["「", "」"], ["『", "』"], ["（", "）"], ["(", ")"], ["【", "】"], ["[", "]"],
  ["〈", "〉"], ["《", "》"], ["“", "”"], ["‘", "’"],
]);
const SOFT_BREAKS = new Set(["、", "，", ",", "；", ";", "：", ":", " "]);
const DIGIT = /\p{Decimal_Number}/u;

export const MAX_STREAMING_SPEECH_SEGMENT_CHARACTERS = 120;
const MIN_SOFT_BREAK_CHARACTERS = 36;

/**
 * Buffers model deltas until a sentence is closed. This prevents VOICEVOX from
 * speaking an unfinished word while still bounding latency for punctuation-free
 * responses.
 */
export class StreamingSpeechSegmenter {
  private buffer = "";
  private quoteClosers: string[] = [];

  public push(delta: string): readonly string[] {
    if (delta) this.buffer += delta;
    return this.drain(false);
  }

  public complete(): readonly string[] {
    return this.drain(true);
  }

  public discard(): void {
    this.buffer = "";
    this.quoteClosers = [];
  }

  private drain(flush: boolean): readonly string[] {
    const segments: string[] = [];
    while (this.buffer) {
      const sentenceEnd = findSentenceEnd(this.buffer, this.quoteClosers);
      if (sentenceEnd !== null && sentenceEnd <= MAX_STREAMING_SPEECH_SEGMENT_CHARACTERS) {
        this.take(sentenceEnd, segments);
        continue;
      }

      if (this.buffer.length > MAX_STREAMING_SPEECH_SEGMENT_CHARACTERS) {
        const soft = findSoftBreak(this.buffer, this.quoteClosers);
        if (soft !== null) {
          this.take(soft, segments);
          continue;
        }
        // The target is not a hard cut. Preserve long unpunctuated names and quotes.
        if (sentenceEnd !== null) {
          this.take(sentenceEnd, segments);
          continue;
        }
      }

      if (flush) this.take(this.buffer.length, segments);
      break;
    }
    return segments;
  }

  private take(end: number, segments: string[]): void {
    const raw = this.buffer.slice(0, end);
    const segment = raw.trim();
    this.quoteClosers = remainingClosers(raw, this.quoteClosers);
    this.buffer = this.buffer.slice(end).trimStart();
    if (segment) segments.push(segment);
  }
}

function remainingClosers(text: string, previous: readonly string[]): string[] {
  const pending = [...previous];
  for (const symbol of text) {
    trackQuote(symbol, pending);
  }
  return pending;
}

function trackQuote(symbol: string, pending: string[]): void {
  const closer = QUOTE_CLOSERS.get(symbol);
  if (closer) pending.push(closer);
  else if (symbol === pending.at(-1)) pending.pop();
}

function findSentenceEnd(value: string, previous: readonly string[]): number | null {
  const pending = [...previous];
  for (let index = 0; index < value.length; index += 1) {
    const symbol = value[index] ?? "";
    trackQuote(symbol, pending);
    if (!SENTENCE_ENDINGS.has(symbol)) continue;
    let end = index + 1;
    while (end < value.length && SENTENCE_ENDINGS.has(value[end] ?? "")) end += 1;
    while (end < value.length && TRAILING_CLOSERS.has(value[end] ?? "")) {
      trackQuote(value[end] ?? "", pending);
      end += 1;
    }
    if (!pending.length) return end;
    index = end - 1;
  }
  return null;
}

function findSoftBreak(value: string, previous: readonly string[]): number | null {
  const pending = [...previous];
  let softBreak: number | null = null;
  for (let index = 0; index < MAX_STREAMING_SPEECH_SEGMENT_CHARACTERS; index += 1) {
    const symbol = value[index] ?? "";
    trackQuote(symbol, pending);
    if (index >= MIN_SOFT_BREAK_CHARACTERS && !pending.length && SOFT_BREAKS.has(symbol)
      && !(DIGIT.test(value[index - 1] ?? "") && DIGIT.test(value[index + 1] ?? ""))) {
      softBreak = index + 1;
    }
  }
  return softBreak;
}
