import loader from "@mediapipe/tasks-vision/vision_wasm_module_internal.js?url";
import binary from "@mediapipe/tasks-vision/vision_wasm_module_internal.wasm?url";
import { FaceLandmarker, HandLandmarker } from "@mediapipe/tasks-vision";
import type { CameraGestureKind, CameraObservation } from "./CameraGestureRouter";
import type { CameraWorkerReply, CameraWorkerRequest } from "./cameraWorkerProtocol";
import { readFacePose } from "./FacePoseObservation";
import { readOpenPalm } from "./PalmObservation";

const worker = globalThis as unknown as {
  onmessage: ((event: MessageEvent<CameraWorkerRequest>) => void) | null;
  postMessage(reply: CameraWorkerReply): void;
};
const loaderUrl = new URL(loader, globalThis.location.href).href;
const binaryUrl = new URL(binary, globalThis.location.href).href;
if ([loaderUrl, binaryUrl].some((url) => new URL(url).origin !== globalThis.location.origin)) {
  throw new Error("The camera runtime must be served locally.");
}
const nativeFetch = globalThis.fetch.bind(globalThis);
// This dedicated worker, not the app window, denies the pinned SDK's network
// telemetry. Its only network primitive is a GET of the bundled WASM binary.
Object.defineProperty(globalThis, "fetch", {
  value: (input: RequestInfo | URL, options?: RequestInit) => {
    const url = input instanceof Request ? input.url : new URL(input, globalThis.location.href).href;
    const method = options?.method ?? (input instanceof Request ? input.method : "GET");
    if (url !== binaryUrl || method !== "GET" || options?.body != null) {
      return Promise.reject(new Error("Camera runtime network request denied."));
    }
    return nativeFetch(binaryUrl, { credentials: "omit", mode: "same-origin", redirect: "error" });
  },
});
for (const key of ["XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker", "SharedWorker"]) {
  Object.defineProperty(globalThis, key, { value: undefined });
}
// MediaPipe falls back from classic importScripts to a module hook in module workers.
Object.defineProperty(globalThis, "importScripts", {
  value: () => { throw new TypeError("Only the bundled ES module loader is available."); },
});
Object.defineProperty(globalThis, "import", {
  value: (url: string) => url === loaderUrl
    ? import(/* @vite-ignore */ loaderUrl)
    : Promise.reject(new Error("Camera runtime import denied.")),
});

type Recognizer =
  | { readonly kind: "wave"; readonly model: HandLandmarker }
  | { readonly kind: "nod"; readonly model: FaceLandmarker };

let recognizer: Recognizer | undefined;
let starting = false;
worker.onmessage = ({ data }) => {
  if (data.type === "start") {
    if (starting || recognizer) return;
    starting = true;
    void start(data.kind, data.bytes);
    return;
  }
  const { bitmap, frameId, atMs } = data;
  try {
    if (!recognizer) throw new Error("Camera recognizer not ready.");
    const started = performance.now();
    let observation: CameraObservation;
    if (recognizer.kind === "wave") {
      const result = recognizer.model.detectForVideo(bitmap, atMs);
      const hand = result.landmarks[0], side = result.handedness[0]?.[0];
      const sample = hand && side && side.score >= 0.65
        ? readOpenPalm(hand, side.categoryName, bitmap.width / bitmap.height) : null;
      observation = { kind: "wave", sample, atMs };
    } else {
      const result = recognizer.model.detectForVideo(bitmap, atMs);
      const pose = result.faceLandmarks.length === 1
        ? readFacePose(result.facialTransformationMatrixes[0], result.faceLandmarks[0]!) : null;
      observation = { kind: "nod", sample: pose, atMs };
    }
    worker.postMessage({ type: "observation", frameId, observation, inferenceMs: performance.now() - started });
  } catch {
    worker.postMessage({ type: "error", frameId });
  } finally {
    bitmap.close();
  }
};

async function start(kind: CameraGestureKind, bytes: ArrayBuffer): Promise<void> {
  try {
    const wasm = { wasmLoaderPath: loaderUrl, wasmBinaryPath: binaryUrl };
    const options = {
      baseOptions: { modelAssetBuffer: new Uint8Array(bytes), delegate: "CPU" },
      runningMode: "VIDEO",
    } as const;
    recognizer = kind === "wave"
      ? { kind, model: await HandLandmarker.createFromOptions(wasm, {
        ...options, numHands: 1, minHandDetectionConfidence: 0.60,
        minHandPresenceConfidence: 0.62, minTrackingConfidence: 0.55,
      }) }
      : { kind, model: await FaceLandmarker.createFromOptions(wasm, {
        ...options, numFaces: 1, minFaceDetectionConfidence: 0.65,
        minFacePresenceConfidence: 0.65, minTrackingConfidence: 0.60,
        outputFacialTransformationMatrixes: true, outputFaceBlendshapes: false,
      }) };
    worker.postMessage({ type: "ready" });
  } catch {
    worker.postMessage({ type: "error" });
  } finally {
    starting = false;
  }
}
