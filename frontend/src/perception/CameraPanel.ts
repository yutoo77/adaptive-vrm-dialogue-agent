import { CAMERA_OBSERVATION_TTL_MS, CameraGestureRouter } from "./CameraGestureRouter";
import type { CameraGestureEvent, CameraGestureKind } from "./CameraGestureRouter";
import { CameraSamplingBudget } from "./CameraSamplingBudget";
import type { CameraWorkerReply, CameraWorkerRequest } from "./cameraWorkerProtocol";

export type { CameraGestureEvent } from "./CameraGestureRouter";

export interface CameraWaveEvent {
  readonly source: "camera" | "simulation";
  readonly atMs: number;
}

interface CameraPanelActions {
  readonly onWave?: (event: CameraWaveEvent) => void;
  readonly onGesture?: (event: CameraGestureEvent) => void;
  readonly onCapture?: (blob: Blob) => void;
  readonly onStop?: () => void;
  readonly onActiveChange?: (active: boolean) => void;
}

export interface CameraPanel {
  stop(): void;
  dispose(): void;
}

const MODEL_LIMIT = 12 * 1024 * 1024;
const FRAME_INTERVAL_MS = 125;
const DUAL_FRAME_INTERVAL_MS = 85;
const LOAD_TIMEOUT_MS = 20000;
const INFERENCE_TIMEOUT_MS = 1800;

interface Inference {
  readonly kind: CameraGestureKind;
  readonly worker: Worker;
  ready: boolean;
  watchdog: number | undefined;
  lastVideoTime: number;
  sampledFrames: number;
}

interface PendingFrame {
  readonly inference: Inference;
  readonly frameId: number;
  readonly atMs: number;
}

const KINDS = ["wave", "nod"] as const;
const LABELS = { wave: "手振り", nod: "うなずき" } as const;

export function mountCameraPanel(container: HTMLElement, actions: CameraPanelActions): CameraPanel {
  const lifecycle = new AbortController();
  const signal = lifecycle.signal;
  const dialog = container.closest<HTMLDialogElement>("dialog");
  const primaryStart = dialog?.querySelector<HTMLButtonElement>("#vision-camera-start") ?? null;
  container.innerHTML = `
    <section class="vision-camera-live" data-camera-live aria-label="カメラの状態">
      <video data-camera-preview aria-label="カメラのプレビュー" width="240" muted playsinline hidden></video>
      <p class="vision-note" data-camera-status role="status">カメラは停止中です。</p>
      <div class="vision-action-row" data-camera-actions>
        ${primaryStart ? "" : '<button class="vision-primary" type="button" data-camera-start>カメラを使う</button>'}
        <button class="vision-secondary" type="button" data-camera-capture disabled>この場面を共有</button>
        <button class="vision-subtle vision-remove" type="button" data-camera-stop disabled>カメラを止める</button>
      </div>
    </section>
    <details class="vision-disclosure" data-camera-advanced>
      <summary>カメラ・動きの認識</summary>
      <div class="vision-device-fields" data-camera-device-fields>
        <p class="vision-note">手や頭の動きは端末内で認識します。カメラなしでも模擬入力で試せます。</p>
        <label class="vision-field">
          <span>手の認識モデル（任意）</span><input type="file" data-camera-model accept=".task" />
        </label>
        <label class="vision-field">
          <span>頭の動きの認識モデル（任意）</span><input type="file" data-camera-face-model accept=".task" />
        </label>
        <div class="vision-action-row">
          <button class="vision-secondary" type="button" data-camera-simulate>手振りを試す（模擬）</button>
          <button class="vision-secondary" type="button" data-camera-simulate-nod>うなずきを試す（模擬）</button>
        </div>
      </div>
    </details>
  `;
  const video = container.querySelector<HTMLVideoElement>("[data-camera-preview]")!;
  const startButton = primaryStart ?? container.querySelector<HTMLButtonElement>("[data-camera-start]")!;
  const live = container.querySelector<HTMLElement>("[data-camera-live]")!;
  const liveActions = container.querySelector<HTMLElement>("[data-camera-actions]")!;
  const liveHost = dialog?.querySelector("#vision-camera-live-host");
  liveHost?.append(live);
  const stopButton = live.querySelector<HTMLButtonElement>("[data-camera-stop]")!;
  const captureButton = live.querySelector<HTMLButtonElement>("[data-camera-capture]")!;
  const simulateButton = container.querySelector<HTMLButtonElement>("[data-camera-simulate]")!;
  const simulateNodButton = container.querySelector<HTMLButtonElement>("[data-camera-simulate-nod]")!;
  const modelInputs = {
    wave: container.querySelector<HTMLInputElement>("[data-camera-model]")!,
    nod: container.querySelector<HTMLInputElement>("[data-camera-face-model]")!,
  };
  const status = live.querySelector<HTMLParagraphElement>("[data-camera-status]")!;
  captureButton.hidden = !actions.onCapture;
  let active = false;
  let epoch = 0;
  let stream: MediaStream | undefined;
  const router = new CameraGestureRouter();
  const samplingBudget = new CameraSamplingBudget();
  const inferences: Partial<Record<CameraGestureKind, Inference>> = {};
  const inferenceNotice: Partial<Record<CameraGestureKind, string>> = {};
  let currentFrame: PendingFrame | undefined;
  let nextFrameId = 0;
  let frameTimer: number | undefined;
  let nextKind = 0;
  let capturePending = false;
  let videoReady = false;
  let showStatus = false;

  function sync(): void {
    startButton.disabled = active;
    stopButton.disabled = !active;
    captureButton.disabled = !videoReady || capturePending;
    simulateButton.disabled = simulateNodButton.disabled = active;
    video.hidden = !stream;
    live.hidden = Boolean(primaryStart && !showStatus);
    liveActions.hidden = Boolean(primaryStart && !active);
    container.dataset["cameraActive"] = String(active);
  }

  function stopInference(kind: CameraGestureKind): void {
    const inference = inferences[kind];
    if (inference) {
      clearTimeout(inference.watchdog);
      inference.worker.terminate();
      delete inferences[kind];
    }
    if (currentFrame?.inference === inference) currentFrame = undefined;
    router.resetKind(kind);
    samplingBudget.reset(kind);
    if (kind === "wave") {
      delete container.dataset["cameraPalm"];
      delete container.dataset["cameraSampledFrames"];
      delete container.dataset["cameraInferenceMs"];
    } else {
      delete container.dataset["cameraFace"];
      delete container.dataset["cameraFaceSampledFrames"];
      delete container.dataset["cameraFaceInferenceMs"];
    }
  }

  function stop(message = "カメラは停止中です。"): void {
    const reFocus = primaryStart && dialog?.open && document.activeElement === stopButton;
    epoch += 1;
    clearTimeout(frameTimer);
    frameTimer = undefined;
    KINDS.forEach((kind) => {
      stopInference(kind);
      delete inferenceNotice[kind];
    });
    router.invalidate();
    stream?.getTracks().forEach((track) => track.stop());
    stream = undefined;
    capturePending = false;
    videoReady = false;
    if (video.srcObject) video.pause();
    video.srcObject = null;
    status.textContent = message;
    const wasActive = active;
    active = false;
    sync();
    if (reFocus) primaryStart.focus({ preventScroll: true });
    if (wasActive) {
      actions.onActiveChange?.(false);
      actions.onStop?.();
    }
  }

  async function start(): Promise<void> {
    if (active || signal.aborted) return;
    const moveFocus = primaryStart && dialog?.open && document.activeElement === startButton;
    showStatus = true;
    if (!navigator.mediaDevices?.getUserMedia) {
      status.textContent = "この環境ではカメラを使えません。模擬入力や画像共有を試せます。";
      sync();
      return;
    }
    const current = ++epoch;
    router.begin(current, performance.now());
    active = true;
    status.textContent = "カメラの許可を待っています。";
    sync();
    if (moveFocus) stopButton.focus({ preventScroll: true });
    actions.onActiveChange?.(true);
    try {
      const opened = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 15, max: 24 } },
        audio: false,
      });
      if (epoch !== current) {
        opened.getTracks().forEach((track) => track.stop());
        return;
      }
      stream = opened;
      for (const track of opened.getVideoTracks()) {
        track.addEventListener("ended", () => {
          if (current === epoch) stop("カメラとの接続が切れました。");
        }, { once: true });
      }
      video.srcObject = opened;
      sync();
      await video.play();
      if (epoch !== current) return;
      videoReady = true;
      sync();
      KINDS.forEach(startInference);
    } catch (error: unknown) {
      if (epoch !== current) return;
      const denied = error instanceof DOMException && error.name === "NotAllowedError";
      stop(denied
        ? "カメラの許可がありません。画像共有や文字対話は引き続き使えます。"
        : "カメラを起動できませんでした。画像共有や文字対話は引き続き使えます。");
    }
  }

  function updateRecognitionStatus(): void {
    if (!videoReady) return;
    const ready = KINDS.filter((kind) => inferences[kind]?.ready).map((kind) => LABELS[kind]);
    const notices = KINDS.map((kind) => inferenceNotice[kind]).filter(Boolean).join("");
    const loading = KINDS.some((kind) => inferences[kind] && !inferences[kind]?.ready);
    status.textContent = "カメラ作動中です。"
      + (ready.length ? ready.join("・") + "を端末内で認識しています。" : "")
      + (loading ? "認識を準備しています。" : "")
      + notices
      + (!ready.length && !loading && !notices ? "モデルを選ぶと手振りや頭の動きを認識できます。" : "");
  }

  function emit(event: CameraGestureEvent | null): void {
    if (!event) return;
    actions.onGesture?.(event);
    if (event.kind === "wave") actions.onWave?.({ source: event.source, atMs: event.atMs });
  }

  function startInference(kind: CameraGestureKind): void {
    stopInference(kind);
    delete inferenceNotice[kind];
    if (!videoReady) return;
    const file = modelInputs[kind].files?.[0];
    if (!file) {
      updateRecognitionStatus();
      return;
    }
    if (!file.name.toLowerCase().endsWith(".task") || file.size <= 0 || file.size > MODEL_LIMIT) {
      inferenceNotice[kind] = LABELS[kind] + "用の12MB以下の認識モデル（.task）を選んでください。";
      updateRecognitionStatus();
      return;
    }
    try {
      const worker = new Worker(new URL("./cameraLandmarkerWorker.ts", import.meta.url), { type: "module" });
      const current: Inference = {
        worker, kind, ready: false, watchdog: undefined, lastVideoTime: -1, sampledFrames: 0,
      };
      inferences[kind] = current;
      updateRecognitionStatus();
      const fail = (): void => failInference(current);
      worker.addEventListener("error", (event) => {
        event.preventDefault();
        fail();
      });
      worker.addEventListener("messageerror", fail);
      worker.addEventListener("message", ({ data }: MessageEvent<CameraWorkerReply>) => {
        if (inferences[kind] !== current) return;
        if (data.type === "ready") {
          if (current.ready) return;
          clearTimeout(current.watchdog);
          current.ready = true;
          updateRecognitionStatus();
          clearTimeout(frameTimer);
          frameTimer = undefined;
          scheduleSample();
          return;
        }
        if (data.type === "error" && data.frameId === undefined) {
          if (!current.ready) fail();
          return;
        }
        // Old duplicate replies cannot release the shared slot/watchdog or repaint a newer frame.
        const pending = currentFrame;
        if (pending?.inference !== current || data.frameId !== pending.frameId) return;
        if (data.type === "error" || data.observation.kind !== kind || data.observation.atMs !== pending.atMs
          || !Number.isFinite(data.inferenceMs) || data.inferenceMs < 0) {
          fail();
          return;
        }
        clearTimeout(current.watchdog);
        currentFrame = undefined;
        const now = performance.now();
        samplingBudget.observe(kind, pending.atMs, now, data.inferenceMs);
        const event = router.observe(data.observation, epoch, now);
        const expired = now - pending.atMs > CAMERA_OBSERVATION_TTL_MS;
        if (kind === "wave") container.dataset["cameraPalm"] = String(!expired && data.observation.sample !== null);
        else container.dataset["cameraFace"] = String(!expired && data.observation.sample !== null);
        if (expired) return;
        current.sampledFrames += 1;
        if (kind === "wave") {
          container.dataset["cameraInferenceMs"] = String(Math.round(data.inferenceMs));
          container.dataset["cameraSampledFrames"] = String(current.sampledFrames);
        } else {
          container.dataset["cameraFaceInferenceMs"] = String(Math.round(data.inferenceMs));
          container.dataset["cameraFaceSampledFrames"] = String(current.sampledFrames);
        }
        emit(event);
      });
      current.watchdog = window.setTimeout(fail, LOAD_TIMEOUT_MS);
      void file.arrayBuffer().then((bytes) => {
        if (inferences[kind] !== current) return;
        const request: CameraWorkerRequest = { type: "start", kind, bytes };
        worker.postMessage(request, [bytes]);
      }).catch(fail);
    } catch {
      inferenceNotice[kind] = LABELS[kind] + "認識を準備できませんでした。静止画共有は使えます。";
      updateRecognitionStatus();
    }
  }

  function failInference(current: Inference): void {
    const kind = current.kind;
    if (inferences[kind] !== current) return;
    stopInference(kind);
    inferenceNotice[kind] = LABELS[kind] + "認識が停止しました。静止画共有は使えます。";
    updateRecognitionStatus();
  }

  function scheduleSample(): void {
    if (frameTimer !== undefined || !videoReady) return;
    const ready = KINDS.filter((kind) => inferences[kind]?.ready);
    if (!ready.length) return;
    const now = performance.now();
    const healthyCount = ready.filter((kind) => samplingBudget.allows(kind, now)).length;
    const delay = healthyCount > 1 ? DUAL_FRAME_INTERVAL_MS : healthyCount ? FRAME_INTERVAL_MS
      : Math.max(FRAME_INTERVAL_MS, Math.min(...ready.map((kind) => samplingBudget.retryAt(kind))) - now);
    frameTimer = window.setTimeout(() => {
      frameTimer = undefined;
      if (!currentFrame) void sample();
      scheduleSample();
    }, delay);
  }

  async function sample(): Promise<void> {
    if (!videoReady || video.readyState < 2 || video.videoWidth < 1 || video.videoHeight < 1) return;
    let current: Inference | undefined;
    // Two selected models share one in-flight frame and take turns, rather than creating a backlog.
    for (let i = 0; i < KINDS.length; i += 1) {
      const index = (nextKind + i) % KINDS.length;
      const candidate = inferences[KINDS[index]!];
      if (candidate?.ready && candidate.lastVideoTime !== video.currentTime
        && samplingBudget.allows(candidate.kind, performance.now())) {
        current = candidate;
        nextKind = (index + 1) % KINDS.length;
        break;
      }
    }
    if (!current) return;
    const frameTarget = current;
    const atMs = performance.now();
    const pending = { inference: frameTarget, frameId: ++nextFrameId, atMs };
    currentFrame = pending;
    current.lastVideoTime = video.currentTime;
    current.watchdog = window.setTimeout(() => failInference(frameTarget), INFERENCE_TIMEOUT_MS);
    let bitmap: ImageBitmap | undefined;
    try {
      const scale = Math.min(1, 384 / Math.max(video.videoWidth, video.videoHeight));
      bitmap = await createImageBitmap(video, {
        resizeWidth: Math.max(1, Math.round(video.videoWidth * scale)),
        resizeHeight: Math.max(1, Math.round(video.videoHeight * scale)),
      });
      if (currentFrame !== pending || inferences[current.kind] !== current) return;
      const request: CameraWorkerRequest = { type: "frame", bitmap, frameId: pending.frameId, atMs };
      current.worker.postMessage(request, [bitmap]);
      bitmap = undefined; // Ownership transferred to the worker.
    } catch {
      failInference(current);
    } finally {
      bitmap?.close();
    }
  }

  function capture(): void {
    if (!videoReady || capturePending || !actions.onCapture || video.readyState < 2) return;
    const current = epoch;
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 768 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
    canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
    const context = canvas.getContext("2d");
    if (!context) return;
    capturePending = true;
    sync();
    try {
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      canvas.toBlob((blob) => {
        canvas.width = 0;
        canvas.height = 0;
        if (epoch !== current || !videoReady) return;
        capturePending = false;
        sync();
        if (blob) actions.onCapture?.(blob);
        else status.textContent = "静止画を用意できませんでした。";
      }, "image/jpeg", 0.8);
    } catch {
      capturePending = false;
      sync();
      status.textContent = "静止画を用意できませんでした。";
    }
  }

  startButton.addEventListener("click", () => { void start(); }, { signal });
  stopButton.addEventListener("click", () => stop(), { signal });
  captureButton.addEventListener("click", capture, { signal });
  for (const kind of KINDS) {
    modelInputs[kind].addEventListener("change", () => startInference(kind), { signal });
  }
  function simulate(kind: CameraGestureKind): void {
    if (active) return;
    const event = router.simulate(kind, performance.now());
    if (!event) return;
    status.textContent = LABELS[kind] + "を模擬しました。カメラ映像は使っていません。";
    showStatus = true;
    sync();
    emit(event);
  }
  simulateButton.addEventListener("click", () => simulate("wave"), { signal });
  simulateNodButton.addEventListener("click", () => simulate("nod"), { signal });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && active) stop();
  }, { signal });
  window.addEventListener("pagehide", () => stop(), { signal });
  sync();
  return {
    stop: () => stop(),
    dispose: () => {
      lifecycle.abort();
      stop();
      if (liveHost) live.remove();
      for (const kind of KINDS) modelInputs[kind].value = "";
    },
  };
}
