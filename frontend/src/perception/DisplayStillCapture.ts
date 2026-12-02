const SIDE = 640;
const MAX_JPEG_BYTES = 768 * 1024;

function drawStill(source: CanvasImageSource, width: number, height: number): HTMLCanvasElement {
  if (!width || !height) throw new Error("No image frame.");
  const scale = Math.min(1, SIDE / Math.max(width, height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Cannot read image frame.");
  context.fillStyle = "white";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas;
}

async function encodeStill(canvas: HTMLCanvasElement): Promise<Blob> {
  try {
    return await new Promise<Blob>((resolve, reject) => canvas.toBlob(
      (image) => image && image.size <= MAX_JPEG_BYTES ? resolve(image) : reject(new Error("Cannot encode image.")),
      "image/jpeg", 0.84,
    ));
  } finally {
    canvas.width = canvas.height = 0;
  }
}

/** Resize and discard metadata before handing one still to the local API. */
export async function normalizeStill(blob: Blob, signal?: AbortSignal): Promise<Blob> {
  signal?.throwIfAborted();
  if (!["image/jpeg", "image/png", "image/webp"].includes(blob.type) || blob.size > 8 * 1024 * 1024) {
    throw new Error("JPEG・PNG・WebPの画像（8MB以下）を選んでください。");
  }
  const bitmap = await createImageBitmap(blob);
  try {
    signal?.throwIfAborted();
    if (bitmap.width * bitmap.height > 20_000_000) throw new Error("画像の解像度が大きすぎます。");
    const image = await encodeStill(drawStill(bitmap, bitmap.width, bitmap.height));
    signal?.throwIfAborted();
    return image;
  } finally {
    bitmap.close();
  }
}

function untilFirstFrame(video: HTMLVideoElement, track: MediaStreamTrack, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const events = new AbortController();
    const timeout = window.setTimeout(fail, 4000);
    function settle(error?: Error): void {
      if (events.signal.aborted) return;
      events.abort();
      clearTimeout(timeout);
      if (error) reject(error);
      else resolve();
    }
    function fail(): void { settle(new Error("No display frame.")); }
    function ready(): void {
      if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && video.videoWidth && video.videoHeight) settle();
    }
    const options = { signal: events.signal };
    signal.addEventListener("abort", () => settle(new DOMException("Display capture cancelled.", "AbortError")), options);
    track.addEventListener("ended", fail, options);
    video.addEventListener("loadeddata", ready, options);
    video.addEventListener("error", fail, options);
    if (signal.aborted) settle(new DOMException("Display capture cancelled.", "AbortError"));
    else if (track.readyState === "ended") fail();
    else {
      ready();
      if (!events.signal.aborted) void video.play().catch(fail);
    }
  });
}

/** Call directly from user activation. Never request audio or keep a stream after drawing a frame. */
export async function captureDisplayStill(signal: AbortSignal): Promise<Blob> {
  signal.throwIfAborted();
  const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
  let video: HTMLVideoElement | undefined;
  let canvas: HTMLCanvasElement;
  try {
    signal.throwIfAborted(); // The browser picker cannot be cancelled by the app; close a late grant.
    const track = stream.getVideoTracks()[0];
    if (!track) throw new Error("No display track.");
    video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.srcObject = stream;
    await untilFirstFrame(video, track, signal);
    signal.throwIfAborted();
    if (track.readyState !== "live") throw new Error("Display track ended.");
    canvas = drawStill(video, video.videoWidth, video.videoHeight);
  } finally {
    for (const track of stream.getTracks()) track.stop();
    if (video) {
      video.pause();
      video.srcObject = null;
    }
  }
  const result = await encodeStill(canvas);
  signal.throwIfAborted();
  return result;
}
