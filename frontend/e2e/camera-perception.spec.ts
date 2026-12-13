import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

test.use({ video: "off", screenshot: "off", trace: "off" });

interface CameraHarness {
  requests: number;
  events: string[];
  gestures: string[];
  active: boolean[];
  capture: number;
  stopCount: number;
  tracks: MediaStreamTrack[];
  releasePermission: (() => void) | undefined;
  startMotion: () => void;
  frameRequests: number;
  releaseFrame: (() => void) | undefined;
  sampled: { wave: number[]; nod: number[] };
}

declare global {
  interface Window {
    cameraHarness: CameraHarness;
    unsolicitedCameraRequests: number;
    appStageFrames: StageFrame[];
    appCameraReplies: { atMs: number; observedAtMs: number; present: boolean }[];
  }
}

interface StageFrame {
  atMs: number;
  motion: string | null;
  leftElbowRollDegrees: number | null;
  rightElbowRollDegrees: number | null;
}

async function mount(
  page: Page,
  mode: "static" | "deferred" | "image" | "face" | "scripted" = "static",
  actualApp = false,
): Promise<void> {
  if (!actualApp) await page.route("**/__camera_harness__", (route) => route.fulfill({
    contentType: "text/html",
    body: "<!doctype html><html lang='ja'><meta charset='utf-8'><div id='camera'></div></html>",
  }));
  await page.goto(actualApp ? "/?phase1-timing" : "/__camera_harness__");
  await page.evaluate(async ({ source, app }) => {
    const harness: CameraHarness = {
      requests: 0, events: [], gestures: [], active: [], capture: 0, stopCount: 0, tracks: [],
      releasePermission: undefined, startMotion: () => undefined, frameRequests: 0, releaseFrame: undefined,
      sampled: { wave: [], nod: [] },
    };
    window.cameraHarness = harness;
    const canvas = document.createElement("canvas");
    canvas.width = 384;
    canvas.height = 288;
    const ctx = canvas.getContext("2d")!;
    const image = new Image();
    const faceFrames = new Map<number, HTMLImageElement>();
    const faceSequence = [0, 3, 5, 7, 9, 11, 13, 16, 20, 20, 20, 20, 16, 13, 11, 9, 7, 5, 3, 0];
    if (source === "image") {
      image.src = "/__camera_hand_fixture__";
      await image.decode();
    } else if (source === "face") {
      await Promise.all(Array.from(new Set(faceSequence), async (angle) => {
        const frame = new Image();
        frame.src = "/__camera_face_" + angle + ".png";
        await frame.decode();
        faceFrames.set(angle, frame);
      }));
    }
    let motionStart: number | undefined;
    harness.startMotion = () => { motionStart = performance.now(); };
    function draw(): void {
      ctx.fillStyle = "#f3f3f3";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      if (source === "image") {
        // One public still (not a recorded person) translated on a synthetic background.
        // The official right_hands fixture has two hands. Crop to its right-hand half.
        const sourceWidth = image.naturalWidth / (image.naturalWidth / image.naturalHeight > 1.5 ? 2 : 1);
        const aspect = sourceWidth / image.naturalHeight;
        const width = Math.min(210, 220 * aspect);
        const offset = motionStart === undefined ? 0 : 42 * Math.sin((performance.now() - motionStart) / 150);
        ctx.drawImage(
          image, image.naturalWidth - sourceWidth, 0, sourceWidth, image.naturalHeight,
          (384 - width) / 2 + offset, (288 - width / aspect) / 2, width, width / aspect,
        );
      } else if (source === "face") {
        const index = motionStart === undefined ? 0 : Math.floor((performance.now() - motionStart) / 100);
        const frame = faceFrames.get(faceSequence[index] ?? 0)!;
        const ratio = Math.min(canvas.width / frame.naturalWidth, canvas.height / frame.naturalHeight);
        const width = frame.naturalWidth * ratio, height = frame.naturalHeight * ratio;
        ctx.drawImage(frame, (canvas.width - width) / 2, (canvas.height - height) / 2, width, height);
      } else {
        ctx.fillStyle = "#2b6b48";
        ctx.fillRect(40 + (Date.now() % 100), 60, 60, 40);
      }
    }
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      configurable: true,
      value: async (constraints: MediaStreamConstraints) => {
        if (constraints.audio !== false) throw new Error("Expected video-only capture.");
        harness.requests += 1;
        draw();
        const stream = canvas.captureStream(20);
        const track = stream.getVideoTracks()[0]!;
        harness.tracks.push(track);
        const timer = window.setInterval(() => {
          if (track.readyState === "ended") clearInterval(timer);
          else draw();
        }, 40);
        if (source === "deferred") await new Promise<void>((resolve) => { harness.releasePermission = resolve; });
        return stream;
      },
    });
    if (source === "scripted") {
      class ScriptedRecognizer extends EventTarget {
        private first: object | undefined;

        constructor() { super(); }

        public postMessage(message: { type: string; bitmap?: ImageBitmap; atMs: number; frameId: number }): void {
          const send = (data: object): void => { this.dispatchEvent(new MessageEvent("message", { data })); };
          if (message.type === "start") {
            queueMicrotask(() => send({ type: "ready" }));
            return;
          }
          message.bitmap?.close();
          const count = ++harness.frameRequests;
          const observation = {
            type: "observation", frameId: message.frameId, inferenceMs: count,
            observation: {
              kind: "wave", atMs: message.atMs, sample: { x: 0.48, y: 0.5, width: 0.1, side: "Right" },
            },
          };
          if (count === 1) {
            this.first = observation;
            queueMicrotask(() => send(observation));
          } else if (count === 2) {
            // Replaying a response while the next frame is in flight must not release its slot.
            queueMicrotask(() => send(this.first!));
            window.setTimeout(() => send(observation), 45);
          } else if (count === 3) {
            // Valid identity, expired timestamp. Receives no gesture and may not update live samples.
            window.setTimeout(() => send(observation), 390);
          } else {
            harness.releaseFrame = () => send(observation);
          }
        }

        public terminate(): void {}
      }
      Object.defineProperty(window, "Worker", { configurable: true, value: ScriptedRecognizer });
    }
    const target = document.querySelector<HTMLElement>(app ? "#character-camera-panel" : "#camera")!;
    const record = new MutationObserver(() => {
      const frame = Number(target.dataset["cameraSampledFrames"]);
      const faceFrame = Number(target.dataset["cameraFaceSampledFrames"]);
      if (frame > harness.sampled.wave.length) harness.sampled.wave.push(Number(target.dataset["cameraInferenceMs"]));
      if (faceFrame > harness.sampled.nod.length) harness.sampled.nod.push(Number(target.dataset["cameraFaceInferenceMs"]));
    });
    record.observe(target, {
      attributes: true, attributeFilter: ["data-camera-sampled-frames", "data-camera-face-sampled-frames"],
    });
    if (app) return;
    const modulePath = "/src/perception/CameraPanel.ts";
    const { mountCameraPanel } = await import(modulePath) as typeof import("../src/perception/CameraPanel");
    mountCameraPanel(target, {
      onWave: ({ source: origin }) => harness.events.push(origin),
      onGesture: ({ kind, source: origin }) => harness.gestures.push(kind + ":" + origin),
      onStop: () => { harness.stopCount += 1; },
      onActiveChange: (active) => harness.active.push(active),
      onCapture: (blob) => { harness.capture = blob.size; },
    });
  }, { source: mode, app: actualApp });
}

async function logInferenceSummary(page: Page, kind: "wave" | "nod"): Promise<void> {
  const times = await page.evaluate((target) => window.cameraHarness.sampled[target], kind);
  const warm = times.slice(3).sort((a, b) => a - b);
  expect(warm.length).toBeGreaterThan(0);
  console.log("Synthetic frame worker inference", {
    kind, frames: times.length, excludedColdFrames: 3,
    p50Ms: warm[Math.ceil(warm.length * 0.5) - 1], p95Ms: warm[Math.ceil(warm.length * 0.95) - 1],
  });
}

test("opens the camera only on click, transfers one explicitly shared frame, and stops tracks", async ({ page, baseURL }) => {
  const external: string[] = [];
  const origin = new URL(baseURL!).origin;
  page.on("request", (request) => {
    if (new URL(request.url()).origin !== origin) external.push(request.url());
  });
  await mount(page);
  expect(await page.evaluate(() => window.cameraHarness.requests)).toBe(0);
  await page.locator("[data-camera-advanced] > summary").click();
  await page.getByRole("button", { name: "手振りを試す（模擬）" }).click();
  await page.getByRole("button", { name: "手振りを試す（模擬）" }).click();
  expect(await page.evaluate(() => window.cameraHarness.events)).toEqual(["simulation"]);
  expect(await page.evaluate(() => window.cameraHarness.requests)).toBe(0);
  expect(await page.evaluate(() => window.cameraHarness.gestures)).toEqual(["wave:simulation"]);
  await expect.poll(() => page.evaluate(() => {
    document.querySelector<HTMLButtonElement>("[data-camera-simulate-nod]")!.click();
    return window.cameraHarness.gestures;
  })).toEqual(["wave:simulation", "nod:simulation"]);
  expect(await page.evaluate(() => window.cameraHarness.requests)).toBe(0);

  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("カメラ作動中");
  expect(await page.evaluate(() => window.cameraHarness.capture)).toBe(0);
  await page.getByRole("button", { name: "この場面を共有" }).click();
  await expect.poll(() => page.evaluate(() => window.cameraHarness.capture)).toBeGreaterThan(0);
  await page.getByRole("button", { name: "カメラを止める" }).click();
  await expect(page.locator("[data-camera-preview]")).toBeHidden();
  expect(await page.evaluate(() => window.cameraHarness.tracks.map((track) => track.readyState))).toEqual(["ended"]);
  expect(await page.evaluate(() => window.cameraHarness.active)).toEqual([true, false]);
  expect(await page.evaluate(() => window.cameraHarness.stopCount)).toBe(1);
  expect(external).toEqual([]);
});

test("keeps camera use visibly labelled in the composer until the user stops it", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.abort());
  await page.setViewportSize({ width: 390, height: 844 });
  await mount(page, "static", true);
  const entry = page.locator("#vision-open");
  await entry.click();
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("カメラ作動中");
  await page.locator("#vision-close").click();
  await expect(entry).toHaveAccessibleName("カメラ中");
  expect(await page.locator("#vision-open-label").evaluate(e => {
    const box = e.getBoundingClientRect();
    return getComputedStyle(e).clip === "auto" && box.width > 12 && box.height > 8;
  })).toBe(true);
  await entry.click();
  await page.getByRole("button", { name: "カメラを止める" }).click();
  await page.locator("#vision-close").click();
  await expect(entry).toHaveAccessibleName("見せる");
  expect(await page.evaluate(() => window.cameraHarness.tracks.every(track => track.readyState === "ended"))).toBe(true);
});

test("a lost or denied camera leaves file sharing usable and no live-capture control", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.abort());
  await page.setViewportSize({ width: 390, height: 480 });
  await mount(page, "static", true);
  await page.locator("#vision-open").click();
  const start = page.locator("#vision-camera-start");
  const status = page.locator("[data-camera-status]");
  await start.click();
  await expect(status).toContainText("カメラ作動中");
  await page.evaluate(() => window.cameraHarness.tracks[0]!.dispatchEvent(new Event("ended")));
  await expect(status).toContainText("接続が切れました");
  await expect(page.locator("[data-camera-preview]")).toBeHidden();
  await expect(page.locator("#vision-room-camera-stop")).toBeHidden();
  await page.evaluate(() => Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
    value: async () => { throw new DOMException("fixture", "NotAllowedError"); },
  }));
  await start.click();
  await expect(status).toContainText("カメラの許可がありません");
  await expect(page.locator("[data-camera-actions]")).toBeHidden();
  await expect(page.locator("#vision-pick-file")).toBeEnabled();
  await expect(start).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator("#vision-open")).toHaveAccessibleName("見せる");
  expect(await page.evaluate(() => window.cameraHarness.tracks.every(track => track.readyState === "ended"))).toBe(true);
});

test("the room toolbar stops a live camera without reopening the sharing dialog", async ({ page }) => {
  await page.route("**/models/private/character.vrm", route => route.abort());
  await page.setViewportSize({ width: 390, height: 844 });
  await mount(page, "static", true);
  const entry = page.locator("#vision-open");
  const stop = page.getByRole("button", { name: "カメラ停止", exact: true });
  await expect(stop).toBeHidden();
  await entry.click();
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("カメラ作動中");
  await page.locator("#vision-close").click();
  await stop.click();
  await expect(stop).toBeHidden();
  await expect(page.locator("#vision-dialog")).toBeHidden();
  await expect(entry).toBeFocused();
  await expect(entry).toHaveAccessibleName("見せる");
  expect(await page.evaluate(() => window.cameraHarness.tracks.map(track => track.readyState))).toEqual(["ended"]);
  await page.setViewportSize({ width: 390, height: 480 });
  await entry.click();
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("カメラ作動中");
  await page.locator("#vision-close").click();
  await expect(stop).toBeInViewport({ ratio: 1 });
  await stop.click();
  await expect(entry).toHaveAccessibleName("見せる");
  expect(await page.evaluate(() => window.cameraHarness.tracks.map(track => track.readyState))).toEqual(["ended", "ended"]);
});

test("drops a stream granted after stop while permission was pending", async ({ page }) => {
  await mount(page, "deferred");
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("許可を待っています");
  await page.getByRole("button", { name: "カメラを止める" }).click();
  await page.evaluate(() => window.cameraHarness.releasePermission?.());
  await expect.poll(() => page.evaluate(() => window.cameraHarness.tracks.map((track) => track.readyState)))
    .toEqual(["ended"]);
  await expect(page.locator("[data-camera-preview]")).toBeHidden();
  await expect(page.getByRole("button", { name: "この場面を共有" })).toBeDisabled();
  expect(await page.evaluate(() => window.cameraHarness.events)).toEqual([]);
});

test("ignores worker duplicates, expired samples, and replies delivered after camera stop", async ({ page }) => {
  await mount(page, "scripted");
  await page.locator("[data-camera-model]").setInputFiles({
    name: "scripted.task", mimeType: "application/octet-stream", buffer: Buffer.from([0]),
  });
  await page.getByRole("button", { name: "カメラを使う" }).click();
  const panel = page.locator("#camera");
  await expect(panel).toHaveAttribute("data-camera-sampled-frames", "2");
  await expect.poll(() => page.evaluate(() => window.cameraHarness.frameRequests)).toBe(4);
  await expect(panel).toHaveAttribute("data-camera-sampled-frames", "2");
  await expect(panel).toHaveAttribute("data-camera-palm", "false");
  await expect(page.locator("[data-camera-status]")).toContainText("手振りを端末内で認識");

  await page.getByRole("button", { name: "カメラを止める" }).click();
  await page.evaluate(() => window.cameraHarness.releaseFrame?.());
  await expect(panel).not.toHaveAttribute("data-camera-sampled-frames", /.+/);
  expect(await page.evaluate(() => window.cameraHarness.gestures)).toEqual([]);
});

test("opt-in actual MediaPipe model classifies a synthetic moving palm once, not a stationary hand", async ({
  page, baseURL,
}) => {
  const model = process.env["HAND_TASK_PATH"];
  const image = process.env["HAND_IMAGE_PATH"];
  test.skip(!model || !image, "Requires externally prepared, licensed model and test still; no download in CI.");
  const external: string[] = [];
  const origin = new URL(baseURL!).origin;
  page.context().on("request", (request) => {
    if (new URL(request.url()).origin !== origin) external.push(request.url());
  });
  await page.route("**/__camera_hand_fixture__", (route) => route.fulfill({ path: image! }));
  await mount(page, "image");
  await page.locator("[data-camera-model]").setInputFiles(model!);
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("手振りを端末内で認識", { timeout: 20000 });
  await expect(page.locator("#camera")).toHaveAttribute("data-camera-palm", "true", { timeout: 15000 });
  await expect.poll(async () => Number(await page.locator("#camera").getAttribute("data-camera-sampled-frames")))
    .toBeGreaterThan(8);
  expect(await page.evaluate(() => window.cameraHarness.events)).toEqual([]);
  await page.evaluate(() => window.cameraHarness.startMotion());
  await expect.poll(() => page.evaluate(() => window.cameraHarness.events)).toEqual(["camera"]);
  const sampled = Number(await page.locator("#camera").getAttribute("data-camera-sampled-frames"));
  // More than one cooldown has elapsed; a continuous wave still must not retrigger.
  await expect.poll(async () => Number(await page.locator("#camera").getAttribute("data-camera-sampled-frames")))
    .toBeGreaterThan(sampled + 33);
  expect(await page.evaluate(() => window.cameraHarness.events)).toEqual(["camera"]);
  await logInferenceSummary(page, "wave");
  await page.getByRole("button", { name: "カメラを止める" }).click();
  expect(external).toEqual([]);
});

test("opt-in real FaceLandmarker recognizes a synthetic pitch-return once with no remote transport", async ({
  page, baseURL,
}) => {
  const model = process.env["FACE_TASK_PATH"];
  const poses = process.env["FACE_POSE_DIR"];
  test.skip(!model || !poses, "Requires FACE_TASK_PATH and the locally rendered FACE_POSE_DIR; no download in CI.");
  const external: string[] = [];
  const origin = new URL(baseURL!).origin;
  await page.context().route("**/*", (route) => {
    if (new URL(route.request().url()).origin === origin) return route.fallback();
    external.push(route.request().url());
    return route.abort();
  });
  await page.route(/\/__camera_face_(?<angle>0|3|5|7|9|11|13|16|20)\.png$/u, (route) => {
    const angle = route.request().url().match(/_(\d+)\.png$/u)?.[1];
    return route.fulfill({ path: join(poses!, "synthetic-face-" + angle + ".png") });
  });
  await mount(page, "face");
  await page.locator("[data-camera-face-model]").setInputFiles(model!);
  await page.getByRole("button", { name: "カメラを使う" }).click();
  await expect(page.locator("[data-camera-status]")).toContainText("うなずきを端末内で認識", { timeout: 20000 });
  await expect(page.locator("#camera")).toHaveAttribute("data-camera-face", "true", { timeout: 15000 });
  await expect.poll(async () => Number(await page.locator("#camera").getAttribute("data-camera-face-sampled-frames")))
    .toBeGreaterThan(10);
  expect(await page.evaluate(() => window.cameraHarness.gestures)).toEqual([]);
  await page.evaluate(() => window.cameraHarness.startMotion());
  await expect.poll(() => page.evaluate(() => window.cameraHarness.gestures), { timeout: 5000 }).toEqual(["nod:camera"]);
  const count = Number(await page.locator("#camera").getAttribute("data-camera-face-sampled-frames"));
  await expect.poll(async () => Number(await page.locator("#camera").getAttribute("data-camera-face-sampled-frames")))
    .toBeGreaterThan(count + 22);
  expect(await page.evaluate(() => window.cameraHarness.gestures)).toEqual(["nod:camera"]);
  await logInferenceSummary(page, "nod");
  await page.getByRole("button", { name: "カメラを止める" }).click();
  expect(external).toEqual([]);
});

test("opt-in virtual hand reaches the actual AvatarSample_A stage and yielding to a draft sends nothing", async ({
  page, baseURL,
}) => {
  const model = process.env["HAND_TASK_PATH"];
  const image = process.env["HAND_IMAGE_PATH"];
  const vrm = process.env["CAMERA_VRM_PATH"];
  test.skip(!model || !image || !vrm, "Requires the licensed sample VRM plus the local hand model and fixture.");
  const bytes = await readFile(vrm!);
  expect(createHash("sha256").update(bytes).digest("hex"))
    .toBe("89325690dd892aa34d4ee712a7be91306a132c85ebe7f11419d10a708cc81446");

  const origin = new URL(baseURL!).origin;
  const disallowed: string[] = [];
  await page.context().route("**/*", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin && (!url.pathname.startsWith("/api/") || ["GET", "HEAD"].includes(request.method()))) {
      return route.fallback();
    }
    disallowed.push(request.method() + " " + url.pathname);
    return route.abort();
  });
  await page.route("**/__camera_hand_fixture__", (route) => route.fulfill({ path: image! }));
  await page.route("**/models/private/character.vrm", (route) => route.fulfill({
    body: bytes, contentType: "model/gltf-binary",
  }));
  await page.setViewportSize({ width: 450, height: 420 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.addInitScript(() => {
    window.unsolicitedCameraRequests = 0;
    window.appStageFrames = [];
    window.appCameraReplies = [];
    Object.defineProperty(navigator.mediaDevices, "getUserMedia", {
      configurable: true,
      value: async () => {
        window.unsolicitedCameraRequests += 1;
        throw new DOMException("No devices are used in this test.", "NotAllowedError");
      },
    });
    window.addEventListener("adaptive:stage-frame", (event) => {
      window.appStageFrames.push((event as CustomEvent<StageFrame>).detail);
      if (window.appStageFrames.length > 640) window.appStageFrames.shift();
    });
    const NativeWorker = window.Worker;
    window.Worker = class extends NativeWorker {
      constructor(scriptURL: string | URL, options?: WorkerOptions) {
        super(scriptURL, options);
        if (!String(scriptURL).includes("cameraLandmarkerWorker")) return;
        this.addEventListener("message", ({ data }) => {
          if (data?.type !== "observation") return;
          window.appCameraReplies.push({
            atMs: data.observation.atMs, observedAtMs: performance.now(), present: data.observation.sample !== null,
          });
          if (window.appCameraReplies.length > 320) window.appCameraReplies.shift();
        });
      }
    };
  });
  await mount(page, "image", true);
  expect(await page.evaluate(() => window.unsolicitedCameraRequests)).toBe(0);
  await page.locator("#vision-open").click();
  await page.locator("#vision-performance > summary").click();
  await page.getByLabel("しぐさを豊かに").check();
  await expect(page.locator("#stagecraft-version")).toHaveValue("stage");
  await page.locator("[data-camera-model]").setInputFiles(model!);
  await page.getByRole("button", { name: "カメラを使う" }).click();
  const panel = page.locator("#character-camera-panel");
  await expect(panel).toHaveAttribute("data-camera-palm", "true");
  await page.locator("#vision-close").click();
  await expect(page.locator("#vision-dialog")).not.toBeVisible();
  await expect.poll(() => page.evaluate(() => window.appStageFrames.length), { timeout: 10000 }).toBeGreaterThan(0);
  const rest = await page.evaluate(() => window.appStageFrames.at(-1)!);
  expect(rest.motion).not.toBe("wave");
  const movedEnough = ({ rightElbowRollDegrees, leftElbowRollDegrees }: StageFrame): boolean =>
    Math.max(
      Math.abs((rightElbowRollDegrees ?? 0) - (rest.rightElbowRollDegrees ?? 0)),
      Math.abs((leftElbowRollDegrees ?? 0) - (rest.leftElbowRollDegrees ?? 0)),
    ) >= 3;
  await page.evaluate(() => window.cameraHarness.startMotion());
  try {
    await expect.poll(async () => (await page.evaluate(() => window.appStageFrames))
      .filter(({ motion }) => motion === "wave").some(movedEnough)).toBe(true);
  } catch (error) {
    console.log("Actual-camera test diagnostics", await page.evaluate(() => {
      const after = window.appCameraReplies.filter(({ atMs }) => atMs >= (window.appStageFrames[0]?.atMs ?? 0));
      return {
        focused: document.hasFocus(), stageFrames: window.appStageFrames.length,
        waveFrames: window.appStageFrames.filter(({ motion }) => motion === "wave").length,
        replies: after.length, palmFrames: after.filter(({ present }) => present).length,
        late: after.filter(({ observedAtMs, atMs }) => observedAtMs - atMs > 340).length,
        maxFrameGapMs: Math.round(Math.max(0, ...after.slice(1).map(({ atMs }, i) => atMs - after[i]!.atMs))),
      };
    }));
    throw error;
  }
  const draft = page.getByRole("textbox", { name: "メッセージ" });
  await draft.press("a");
  await expect(draft).toHaveValue("a");
  await expect.poll(() => page.evaluate(() => window.appStageFrames.at(-1)?.motion)).not.toBe("wave");
  const frames = await page.evaluate(() => window.appStageFrames);
  const first = frames.findIndex(({ motion }) => motion === "wave");
  const stop = frames.slice(first + 1).find(({ motion }) => motion !== "wave")!;
  const wave = frames.filter(({ motion }) => motion === "wave");
  expect(stop.atMs - frames[first]!.atMs).toBeLessThan(1300);
  expect(frames.slice(first).filter(({ motion }, i, all) => motion === "wave" && all[i - 1]?.motion !== "wave")).toHaveLength(1);
  console.log("Actual AvatarSample_A camera wave", { waveFrames: wave.length, interruptedAfterMs: Math.round(stop.atMs - frames[first]!.atMs) });
  await page.locator("#vision-open").click();
  await page.getByRole("button", { name: "カメラを止める" }).click();
  expect(await page.evaluate(() => window.cameraHarness.tracks.map(({ readyState }) => readyState))).toEqual(["ended"]);
  expect(disallowed).toEqual([]);
});
