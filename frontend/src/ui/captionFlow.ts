// Shape only the visible prefix. Neither a break nor an ellipsis is model text.
const letters = new Intl.Segmenter("ja", { granularity: "grapheme" });
const words = new Intl.Segmenter("ja", { granularity: "word" });
const joinLeft = /^[、。，．・！？!?.,:;）］】」』〉》〕”…ーぁぃぅぇぉゃゅょっァィゥェォャュョッ]/u;
const joinRight = /[（［【「『〈《〔“]$/u;
const particle = /^(に|へ|が|を|は|も|の|と|で|って|た|て|っ|けど|から|まで|です|ます|よ|ね|か|な|だ|たら)$/u;

export function captionBreaks(text: string, width: number, rows: number, measure: (s: string) => number): number[] {
  if (!text || width <= 0 || rows < 1) return [];
  const prefix = text.slice(0, 512);
  const continuation = measure("…");
  const units = [...letters.segment(prefix)];
  const tokens = new Map(Array.from(words.segment(prefix), ({ index, segment }) => [index, segment]));
  const edge = units.map(({ index, segment: next }, i) => {
    const last = units[i - 1]?.segment ?? "";
    if (joinLeft.test(next) || joinRight.test(last)) return 600;
    if (/[。！？!?、，,\s]/u.test(last)) return 0;
    const token = tokens.get(index);
    if (!token) return 110;
    if (particle.test(token)) return 28;
    if (/[にはへとをてがもで]/u.test(last)) return 3;
    return 8;
  });
  type Fit = { score: number; breaks: number[] };
  const memo = new Map<number, Fit>();
  const advances = new Map<string, number>();
  const fit = (from: number, left: number): Fit => {
    const key = from * (rows + 1) + left;
    const cached = memo.get(key);
    if (cached) return cached;
    let best: Fit = { score: Infinity, breaks: [] };
    let size = 0;
    for (let i = from; i < units.length; i++) {
      const unit = units[i]!;
      if (/[\r\n]/u.test(unit.segment)) {
        const tail = left > 1 ? fit(i + 1, left - 1) : { score: 0, breaks: [] };
        best = tail;
        break;
      }
      const advance = advances.get(unit.segment) ?? measure(unit.segment);
      advances.set(unit.segment, advance);
      size += advance;
      if (size > width && i !== from) break;
      const next = units[i + 1];
      const slack = Math.max(0, 1 - size / width);
      if (!next) {
        best = { score: 18 * slack ** 2, breaks: [] };
        break;
      }
      if (/[\r\n]/u.test(next.segment)) continue;
      // Reserve a real glyph only when there is a tail. At the last visible
      // line a clause ending is worth more than filling every character.
      if (left === 1 && size + continuation > width && i !== from) continue;
      const tail = left > 1 ? fit(i + 1, left - 1) : {
        score: 300 + 50 * slack - (edge[i + 1] === 0 && slack < .48 ? 18 : 0), breaks: [],
      };
      // Avoid spending whole lines on a few syllables to chase a later comma.
      const score = (edge[i + 1] ?? 0) + 8 + 50 * slack ** 2 + tail.score;
      if (score < best.score) best = { score, breaks: [next.index, ...tail.breaks] };
    }
    if (from === units.length) best = { score: 0, breaks: [] };
    memo.set(key, best);
    return best;
  };
  return fit(0, rows).breaks;
}

// One cache per utterance. Lock complete lines, not the unfinished last one.
// Resizing, replacing the answer, a font swap or a new turn starts fresh.
export function createCaptionFlow() {
  let before = "";
  let metrics = "";
  let ends: number[] = [];
  return (text: string, width: number, rows: number, measure: (s: string) => number, font: string) => {
    const layout = [width, rows, font].join(":");
    if (layout !== metrics || !text.startsWith(before) || /[\r\n]/u.test(before)) ends = [];
    metrics = layout;
    if (ends.length < rows) {
      const offset = ends.at(-1) ?? 0;
      const next = captionBreaks(text.slice(offset), width, rows - ends.length, measure);
      ends = [...ends, ...next.map(end => offset + end)];
    }
    before = text;
    return ends;
  };
}

/** The source remains a single string in dialogue/receipt state. Only the
 * visible line boundary is marked; the full tail is always reachable. */
export function watchCaption(node: HTMLElement, shape: boolean, resized?: () => void, flow = createCaptionFlow()) {
  let last = "";
  const layout = () => {
    const text = node.textContent ?? "";
    if (!text || !node.clientWidth) return;
    const style = getComputedStyle(node);
    const width = node.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    const rows = Number(style.getPropertyValue("--lines"));
    const key = [width, rows, style.fontSize, style.letterSpacing, text].join(":");
    if (key !== last && shape && rows > 0) {
      const pen = document.createElement("canvas").getContext("2d");
      if (pen) {
        last = key;
        pen.font = [style.fontWeight, style.fontSize, style.fontFamily].join(" ");
        const spacing = parseFloat(style.letterSpacing) || 0;
        const ends = flow(text, width - 1, rows, s => pen.measureText(s).width + spacing, pen.font + spacing);
        const fragment = document.createDocumentFragment();
        let start = 0;
        for (const [index, end] of ends.entries()) {
          const span = document.createElement("span");
          span.style.display = "block";
          if (index + 1 === rows) span.className = "caption-cut";
          span.textContent = text.slice(start, end);
          fragment.append(span);
          start = end;
        }
        fragment.append(text.slice(start));
        node.replaceChildren(fragment);
      }
    }
    resized?.();
  };
  if (typeof ResizeObserver === "undefined") {
    layout();
    return () => {};
  }
  // A different line budget can itself resize the caption. Defer those
  // mutations until the observer has finished delivering this frame.
  let pending = 0;
  const observer = new ResizeObserver(() => {
    if (!pending) pending = requestAnimationFrame(() => {
      pending = 0;
      layout();
    });
  });
  observer.observe(node);
  const reload = () => { last = ""; flow = createCaptionFlow(); layout(); };
  document.fonts?.addEventListener("loadingdone", reload);
  layout();
  return () => {
    observer.disconnect();
    if (pending) cancelAnimationFrame(pending);
    document.fonts?.removeEventListener("loadingdone", reload);
  };
}
