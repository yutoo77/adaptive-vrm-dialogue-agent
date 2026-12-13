import {
  ACESFilmicToneMapping,
  AmbientLight,
  Box3,
  CircleGeometry,
  Color,
  CylinderGeometry,
  DirectionalLight,
  Group,
  MathUtils,
  Mesh,
  MeshPhysicalMaterial,
  Object3D,
  PerspectiveCamera,
  PlaneGeometry,
  Scene,
  ShadowMaterial,
  SphereGeometry,
  SRGBColorSpace,
  TorusGeometry,
  Timer,
  Vector3,
  WebGLRenderer,
  type Material,
} from "three";
import { VRMHumanBoneName, type VRM } from "@pixiv/three-vrm";
import type { SpeechViseme } from "../speech/types";
import type { EmotionalContinuity } from "../dialogue/types";

import {
  DEFAULT_CAMERA_SETTINGS,
  type CameraSettings,
  type CharacterState,
  type ModelDiagnostics,
  type PerformanceGesture,
  type PerformancePlan,
  type ReducedMotionMode,
  performanceEmotionToState,
  resolveReducedMotion,
} from "../types/character";
import { clampCameraSettings } from "../utils/math";
import { getCharacterStatePreset } from "./CharacterStatePresets";
import { CharacterController } from "./CharacterController";
import { deskAttention, measureNeutralEyeHeight, readerViewOffset, resolveCameraFraming } from "./cameraFraming";
import { ExpressiveMotionController } from "./ExpressiveMotionController";
import { RoomPosture } from "./RoomPosture";
import { FrameRateMeter } from "./FrameRateMeter";
import { GazeMotionController } from "./GazeMotionController";
import { IdleMotionController } from "./IdleMotionController";
import { PerformanceMotionController } from "./PerformanceMotionController";
import { disposeVRMModel, loadVRMModel, ModelLoadError } from "./modelLoader";
import { StageDirector } from "./StageDirector";
import type {
  StageDeliveryCue, StageIntent, StageMotionName, StagePerformanceDirection, StagePreferences, StageSpeechClock,
} from "./stagecraftTypes";

export const DEFAULT_MODEL_PATH = "/models/private/character.vrm";
export const MAX_MODEL_BYTES = 200 * 1024 * 1024;

/** Opt-in, local diagnostics from submitted VRM frames; not a measure of perceived motion. */
export interface RenderedStageSample {
  readonly atMs: number;
  readonly motion: StageMotionName | null;
  readonly headYawDegrees: number | null;
  readonly chestPitchDegrees: number | null;
  readonly leftElbowRollDegrees: number | null;
  readonly rightElbowRollDegrees: number | null;
}

export interface VRMViewerEvents {
  readonly onStateChange: (state: CharacterState) => void;
  readonly onExpressionChange: (expression: string) => void;
  readonly onLoadingChange: (loading: boolean, progress: number | null) => void;
  readonly onModelLoaded: (diagnostics: ModelDiagnostics) => void;
  readonly onModelMissing: () => void;
  readonly onWarning: (message: string) => void;
  readonly onError: (message: string) => void;
  readonly onFps: (fps: number) => void;
  readonly onReducedMotionChange: (enabled: boolean, mode: ReducedMotionMode) => void;
  readonly onStageFrame?: (sample: RenderedStageSample) => void;
}

export class VRMViewer {
  private readonly scene = new Scene();
  private readonly camera = new PerspectiveCamera(30, 1, 0.05, 100);
  private readonly renderer: WebGLRenderer;
  private readonly timer = new Timer();
  private readonly frameRate = new FrameRateMeter();
  private readonly placeholder = new Group();
  private readonly lookAtTarget = new Object3D();
  private readonly ambientLight = new AmbientLight(new Color("#eff5f8"), 1.15);
  private readonly keyLight = new DirectionalLight(new Color("#fff9ec"), 2.05);
  private readonly rimLight = new DirectionalLight(new Color("#d3e6f1"), 0.65);
  private readonly controller: CharacterController;
  private readonly idleMotion = new IdleMotionController();
  private readonly room = new RoomPosture();
  private readonly gazeMotion = new GazeMotionController();
  private readonly performanceMotion = new PerformanceMotionController();
  private readonly expressiveMotion = new ExpressiveMotionController();
  private readonly stageDirector = new StageDirector();
  private readonly resizeObserver: ResizeObserver;
  private readonly workspace: HTMLElement | null;
  private readonly readerObserver: MutationObserver | null;
  private lensTransition: { start: number; w: number; h: number; fromX: number; fromY: number; fromZoom: number; toZoom: number; toX: number; toY: number } | null = null;
  private readonly reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
  private currentVRM: VRM | null = null;
  private currentModelHeight = 1.7;
  private currentModelBaseY = 0;
  private currentModelEyeHeight = 1.7 * 0.9;
  private cameraSettings: CameraSettings = DEFAULT_CAMERA_SETTINGS;
  private expressiveMotionEnabled = false;
  private stagecraftEnabled = false;
  private placeholderLean = 0;
  private animationFrameId: number | null = null;
  private loadGeneration = 0;
  private disposed = false;
  private lastStageSampleAt = -Infinity;
  private reducedMotionMode: ReducedMotionMode = "system";
  private emotionalContinuity: EmotionalContinuity | null = null;

  public constructor(
    private readonly container: HTMLElement,
    private readonly events: VRMViewerEvents,
  ) {
    this.renderer = this.createRenderer();
    this.timer.connect(document);
    document.addEventListener("visibilitychange", this.handleVisibilityChange);
    this.controller = new CharacterController({
      onStateChange: events.onStateChange,
      onExpressionChange: events.onExpressionChange,
      onWarning: events.onWarning,
    });

    this.setupScene();
    this.container.append(this.renderer.domElement);
    this.workspace = this.container.closest("#dialogue-workspace");
    this.readerObserver = this.workspace ? new MutationObserver(() => this.reframe(true)) : null;
    if (this.workspace) this.readerObserver?.observe(this.workspace, {
      attributes: true, attributeFilter: ["data-daylight-reader", "data-room-wide"],
    });
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.container);
    this.container.addEventListener("pointermove", this.handlePointerMove);
    this.container.addEventListener("pointerleave", this.handlePointerLeave);
    this.reducedMotionQuery.addEventListener("change", this.handleReducedMotionChange);
    this.applyReducedMotion(this.reducedMotionQuery.matches);
    this.resize();
    this.start();
  }

  public getState(): CharacterState {
    return this.controller.getState();
  }

  public getActiveExpression(): string {
    return this.controller.getActiveExpression();
  }

  public setState(state: CharacterState): void {
    this.performanceMotion.reset();
    this.expressiveMotion.emphasize("none", 0);
    this.controller.setState(state);
  }

  public setPerformance(plan: PerformancePlan): void {
    this.preparePerformance(plan);
    this.playPerformanceGesture(plan.gesture, plan.intensity);
  }

  public preparePerformance(plan: PerformancePlan): void {
    this.controller.applyPerformance(performanceEmotionToState(plan.emotion), plan.intensity);
  }

  public setEmotionalContinuity(continuity: EmotionalContinuity): void {
    this.emotionalContinuity = continuity;
    this.gazeMotion.setBehavior(continuity.gaze_behavior, continuity.intensity);
    this.idleMotion.setContinuityScale(continuity.motion_scale);
  }

  public attentionOnDesk(client: { clientX: number; clientY: number }) {
    const head = this.currentVRM?.humanoid.getRawBoneNode(VRMHumanBoneName.Head);
    if (!head) return null;
    const eyes = this.currentVRM?.lookAt?.getLookAtWorldPosition(new Vector3()) ?? head.getWorldPosition(new Vector3());
    return deskAttention(eyes.project(this.camera), client, this.renderer.domElement.getBoundingClientRect());
  }

  public setSceneAttention(target: { readonly x: number; readonly y: number } | null, cueOwnsMotion = false): void {
    this.room.attending = target !== null;
    this.controller.setPointer(0, 0);
    this.gazeMotion.setAttention(target);
    this.expressiveMotion.setAttention(target);
    this.stageDirector.setAttention(target, cueOwnsMotion);
  }

  public setExpressiveMotion(enabled: boolean): void {
    this.expressiveMotionEnabled = enabled;
    this.syncBodyMode();
  }

  public setStagecraftEnabled(enabled: boolean): void {
    this.stagecraftEnabled = enabled;
    this.syncBodyMode();
  }

  public setStageDirection(intent: StageIntent, intensity?: number, cue?: StageDeliveryCue): void {
    this.stageDirector.setDirection(intent, intensity, cue);
  }

  public beginSpeechStageInterval(
    id: number, direction: StagePerformanceDirection | null, durationMs: number, clock?: StageSpeechClock,
  ): StageMotionName | null {
    return this.stageDirector.beginSpeechInterval(id, direction, durationMs, this.controller.getState(), clock);
  }

  public endSpeechStageInterval(id: number): void {
    this.stageDirector.endSpeechInterval(id);
  }

  public settleSpeechStage(): void {
    this.stageDirector.settleSpeech();
  }

  public get speechIntervalPerformanceEnabled(): boolean {
    return this.stageDirector.active;
  }

  public setStagePreferences(style: StagePreferences): void {
    this.room.frequency = style.frequency ?? 1;
    this.stageDirector.setPreferences(style);
  }

  public getStageMotion(): StageMotionName | null {
    return this.stageDirector.motion;
  }

  public previewStageMotion(motion: StageMotionName, strength?: number): boolean {
    return this.stageDirector.preview(motion, this.controller.getState(), strength);
  }

  public reactToNod(strength?: number): boolean {
    return this.stageDirector.reactToNod(this.controller.getState(), strength);
  }

  private syncBodyMode(): void {
    const enabled = this.expressiveMotionEnabled;
    this.expressiveMotion.setEnabled(enabled && !this.stagecraftEnabled);
    this.stageDirector.setEnabled(enabled && this.stagecraftEnabled);
  }

  public setMotionStrength(strength: number): void {
    this.expressiveMotion.setStrength(strength);
  }

  public setListening(listening: boolean): void {
    this.room.listening = listening;
    this.expressiveMotion.setListening(listening);
    this.stageDirector.setListening(listening);
  }

  public setQuietInput(state: "composing" | "recognizing" | null): void {
    this.room.composing = state !== null;
    this.stageDirector.setQuietInput(state);
  }

  public setSpeaking(speaking: boolean): void {
    this.room.speaking = speaking;
    this.expressiveMotion.setSpeaking(speaking);
    this.stageDirector.setSpeaking(speaking);
  }

  public reactToWave(strength?: number): boolean {
    if (this.stageDirector.active) return this.stageDirector.reactToWave(this.controller.getState(), strength);
    return this.expressiveMotion.reactToWave(this.controller.getState(), strength);
  }

  public cancelExpressiveMotion(): void {
    this.room.cancel();
    this.performanceMotion.reset();
    this.expressiveMotion.cancel();
    this.stageDirector.cancel();
    this.gazeMotion.setAttention(null);
  }

  public returnToEmotionalBaseline(): void {
    this.performanceMotion.reset();
    this.expressiveMotion.emphasize("none", 0);
    this.stageDirector.finishTurn();
    const continuity = this.emotionalContinuity;
    if (!continuity || continuity.emotion === "neutral") {
      this.controller.setState("idle");
      return;
    }
    this.controller.applyPerformance(
      performanceEmotionToState(continuity.emotion),
      Math.min(0.38, continuity.intensity * 0.46),
    );
  }

  public resetEmotionalContinuity(): void {
    this.room.cancel();
    this.emotionalContinuity = null;
    this.expressiveMotion.cancel();
    this.stageDirector.cancel();
    this.gazeMotion.reset();
    this.idleMotion.setContinuityScale(1);
    this.controller.setAmbientGaze(0, 0);
    this.setState("idle");
  }

  public playPerformanceGesture(gesture: PerformanceGesture, intensity: number): void {
    if (this.stageDirector.active) {
      this.stageDirector.onTimedCue(gesture, intensity, this.controller.getState());
      return;
    }
    this.performanceMotion.start(gesture, intensity);
    this.expressiveMotion.emphasize(gesture, intensity);
  }

  public setReducedMotionMode(mode: ReducedMotionMode): boolean {
    this.reducedMotionMode = mode;
    const enabled = resolveReducedMotion(mode, this.reducedMotionQuery.matches);
    this.applyReducedMotion(enabled);
    return enabled;
  }

  public setManualExpression(name: string | null, weight: number): boolean {
    return this.controller.setManualExpression(name, weight);
  }

  public setLipSyncWeight(weight: number): boolean {
    return this.controller.setLipSyncWeight(weight);
  }

  public setLipSyncViseme(viseme: SpeechViseme, weight: number): boolean {
    return this.controller.setLipSyncViseme(viseme, weight);
  }

  public resetLipSync(): void {
    this.controller.resetLipSync();
  }

  public setCameraSettings(settings: CameraSettings): CameraSettings {
    this.cameraSettings = clampCameraSettings(settings);
    this.applyFraming();
    return this.cameraSettings;
  }

  public resetCamera(): CameraSettings {
    return this.setCameraSettings(DEFAULT_CAMERA_SETTINGS);
  }

  public async loadDefaultModel(startupBarrier?: Promise<unknown>): Promise<void> {
    if (startupBarrier) {
      const generation = this.loadGeneration;
      await startupBarrier;
      if (generation !== this.loadGeneration) return;
    }
    if (!this.disposed) await this.loadFromUrl(DEFAULT_MODEL_PATH, true);
  }

  public async loadFile(file: File): Promise<void> {
    if (!file.name.toLowerCase().endsWith(".vrm")) {
      this.events.onError("VRM形式（.vrm）のファイルを選択してください。");
      return;
    }
    if (file.size > MAX_MODEL_BYTES) {
      this.events.onError("ファイルが大きすぎます。200MB以下のVRMを選択してください。");
      return;
    }

    const objectUrl = URL.createObjectURL(file);
    try {
      await this.loadFromUrl(objectUrl, false);
    } finally {
      URL.revokeObjectURL(objectUrl);
    }
  }

  public dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.loadGeneration += 1;
    if (this.animationFrameId !== null) cancelAnimationFrame(this.animationFrameId);
    this.animationFrameId = null;
    this.resizeObserver.disconnect();
    this.readerObserver?.disconnect();
    this.container.removeEventListener("pointermove", this.handlePointerMove);
    this.container.removeEventListener("pointerleave", this.handlePointerLeave);
    this.reducedMotionQuery.removeEventListener("change", this.handleReducedMotionChange);
    document.removeEventListener("visibilitychange", this.handleVisibilityChange);
    this.controller.detachVRM();
    this.timer.dispose();
    if (this.currentVRM) disposeVRMModel(this.currentVRM);
    this.currentVRM = null;
    this.disposePlaceholder();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  private createRenderer(): WebGLRenderer {
    try {
      const renderer = new WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
      renderer.setClearColor(0xffffff, 0);
      renderer.outputColorSpace = SRGBColorSpace;
      renderer.toneMapping = ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.0;
      renderer.shadowMap.enabled = true;
      renderer.domElement.className = "character-canvas";
      renderer.domElement.setAttribute("aria-label", "VRMキャラクター表示領域");
      return renderer;
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      throw new Error(`WebGLを初期化できませんでした: ${detail}`, { cause: error });
    }
  }

  private setupScene(): void {
    this.scene.background = null;
    this.keyLight.position.set(-2.6, 3.6, 3.3);
    this.keyLight.castShadow = true;
    this.keyLight.shadow.mapSize.set(1024, 1024);
    this.rimLight.position.set(2.8, 2.4, -1.5);
    this.scene.add(this.ambientLight, this.keyLight, this.rimLight);

    const floor = new Mesh(new PlaneGeometry(8, 8), new ShadowMaterial({ color: 0x59668f, opacity: 0.14 }));
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.015;
    floor.receiveShadow = true;
    this.scene.add(floor);

    this.createPlaceholder();
    this.scene.add(this.placeholder, this.lookAtTarget);
    this.applyFraming();
  }

  private createPlaceholder(): void {
    const bodyMaterial = new MeshPhysicalMaterial({
      color: new Color("#f1f3ff"),
      roughness: 0.58,
      metalness: 0.02,
      clearcoat: 0.2,
    });
    const accentMaterial = new MeshPhysicalMaterial({
      color: new Color("#8278b8"),
      roughness: 0.5,
      metalness: 0.04,
    });

    const head = new Mesh(new SphereGeometry(0.34, 40, 28), bodyMaterial);
    head.position.y = 1.58;
    head.castShadow = true;
    const torso = new Mesh(new SphereGeometry(0.58, 40, 28), bodyMaterial);
    torso.scale.set(0.82, 1.25, 0.55);
    torso.position.y = 0.82;
    torso.castShadow = true;
    const neck = new Mesh(new CylinderGeometry(0.14, 0.17, 0.25, 24), bodyMaterial);
    neck.position.y = 1.3;
    const halo = new Mesh(new TorusGeometry(0.73, 0.018, 12, 80), accentMaterial);
    halo.position.set(0, 1.23, -0.32);
    halo.rotation.x = Math.PI / 2;
    const platform = new Mesh(new CircleGeometry(0.82, 64), accentMaterial);
    platform.rotation.x = -Math.PI / 2;
    platform.position.y = 0.005;

    this.placeholder.add(head, torso, neck, halo, platform);
  }

  private disposePlaceholder(): void {
    const materials = new Set<Material>();
    this.placeholder.traverse((object) => {
      if (!(object instanceof Mesh)) return;
      object.geometry.dispose();
      const source = Array.isArray(object.material) ? object.material : [object.material];
      source.forEach((material) => materials.add(material));
    });
    materials.forEach((material) => material.dispose());
  }

  private async loadFromUrl(url: string, isDefault: boolean): Promise<void> {
    const generation = ++this.loadGeneration;
    this.events.onLoadingChange(true, null);

    try {
      const loaded = await loadVRMModel(url, (progress) => {
        if (generation === this.loadGeneration) this.events.onLoadingChange(true, progress);
      });
      if (generation !== this.loadGeneration || this.disposed) {
        disposeVRMModel(loaded.vrm);
        return;
      }

      this.replaceModel(loaded.vrm);
      this.events.onModelLoaded(loaded.diagnostics);
    } catch (error: unknown) {
      if (generation !== this.loadGeneration) return;
      const message = error instanceof ModelLoadError ? error.userMessage : "モデルの読み込みに失敗しました。";
      const detail = error instanceof ModelLoadError ? error.detail : error instanceof Error ? error.message : String(error);

      if (isDefault && !this.currentVRM) {
        this.events.onModelMissing();
        this.events.onWarning("既定モデルは未設定です。VRMファイルを選択すると表示できます。");
      } else {
        this.events.onError(message);
        this.events.onWarning(detail);
      }
    } finally {
      if (generation === this.loadGeneration) this.events.onLoadingChange(false, null);
    }
  }

  private replaceModel(vrm: VRM): void {
    this.room.reset();
    this.expressiveMotion.cancel();
    this.stageDirector.cancel();
    this.controller.detachVRM();
    if (this.currentVRM) disposeVRMModel(this.currentVRM);

    this.currentVRM = vrm;
    this.placeholder.visible = false;
    this.scene.add(vrm.scene);
    vrm.scene.traverse((object) => {
      if (object instanceof Mesh) {
        object.castShadow = true;
        object.receiveShadow = true;
      }
    });
    this.measureModel(vrm);
    this.applyFraming();
    this.controller.attachVRM(vrm, this.lookAtTarget);
    this.controller.setGazeFocus(this.camera);
    // Establish the starting pose before the loading overlay leaves. Do not
    // advance spring bones or the application/performance clock to do this.
    this.controller.update(2, { breathOffset: 0, swayAngle: 0, bounceOffset: 0, blinkWeight: 0 },
      { rootOffset: 0, headPitchOffset: 0, headRollOffset: 0 }, this.room.update(0, "idle", null));
    vrm.update(0);
  }

  private measureModel(vrm: VRM): void {
    const box = new Box3().setFromObject(vrm.scene);
    if (box.isEmpty() || ![...box.min.toArray(), ...box.max.toArray()].every(Number.isFinite) || box.max.y <= box.min.y) {
      this.currentModelHeight = 1.7;
      this.currentModelBaseY = 0;
      this.currentModelEyeHeight = measureNeutralEyeHeight(vrm, this.currentModelHeight);
      this.events.onWarning("モデルの大きさを取得できなかったため、標準値で表示します。");
      return;
    }

    const size = box.getSize(new Vector3());
    const center = box.getCenter(new Vector3());
    this.currentModelHeight = MathUtils.clamp(size.y, 0.5, 4.0);
    vrm.scene.position.x -= center.x;
    vrm.scene.position.y -= box.min.y;
    vrm.scene.position.z -= center.z;
    this.currentModelBaseY = vrm.scene.position.y;
    vrm.scene.updateMatrixWorld(true);
    this.currentModelEyeHeight = measureNeutralEyeHeight(vrm, this.currentModelHeight);
  }

  private applyFraming(): void {
    const settings = this.cameraSettings;
    this.controller.setGazeFocus(this.camera);
    if (!this.currentVRM) {
      this.placeholder.scale.setScalar(settings.scale);
      this.placeholder.position.y = settings.modelOffset;
      this.camera.position.set(0, 1.25 + settings.heightOffset, 3.2 * settings.distance);
      this.camera.lookAt(0, 1.2 + settings.lookAtOffset, 0);
      return;
    }

    this.currentVRM.scene.scale.setScalar(settings.scale);
    const modelY = this.currentModelBaseY + settings.modelOffset * this.currentModelHeight;
    this.currentVRM.scene.position.y = modelY;
    this.controller.setRootBaseY(modelY);
    const { cameraY, targetY, distance } = resolveCameraFraming(
      this.currentModelHeight, this.currentModelEyeHeight, this.currentModelBaseY,
      settings, this.camera.fov, this.camera.aspect,
    );
    this.camera.position.set(0, cameraY, distance);
    this.camera.lookAt(0, targetY, 0);
  }

  private reframe(animate = false): void {
    const width = Math.max(1, this.container.clientWidth);
    const height = Math.max(1, this.container.clientHeight);
    this.camera.aspect = width / height;
    this.expressiveMotion.setViewAspect(this.camera.aspect);
    this.stageDirector.setViewAspect(this.camera.aspect);
    const offset = readerViewOffset(width, height, this.workspace?.hasAttribute("data-daylight-reader") ?? false,
      this.workspace?.hasAttribute("data-room-wide") ?? false);
    const view = this.camera.view;
    this.lensTransition = null;
    if (animate && view && !resolveReducedMotion(this.reducedMotionMode, this.reducedMotionQuery.matches)) {
      this.lensTransition = { start: performance.now(), w: width, h: height,
        fromZoom: this.camera.zoom, toZoom: offset.zoom, fromX: view.offsetX, fromY: view.offsetY, toX: offset.x, toY: offset.y };
    } else {
      this.camera.zoom = offset.zoom;
      this.camera.setViewOffset(width, height, offset.x, offset.y, width, height);
    }
    this.applyFraming();
  }

  private resize(): void {
    this.reframe();
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.setSize(Math.max(1, this.container.clientWidth), Math.max(1, this.container.clientHeight), false);
  }

  private start(): void {
    if (this.animationFrameId !== null || this.disposed) return;
    this.timer.reset();
    this.frameRate.reset();
    const animate = (timestamp: number): void => {
      if (this.disposed) return;
      this.animationFrameId = requestAnimationFrame(animate);
      this.timer.update(timestamp);
      this.renderFrame(this.timer.getDelta());
      const fps = this.frameRate.sample(timestamp);
      if (fps !== null) this.events.onFps(fps);
    };
    this.animationFrameId = requestAnimationFrame(animate);
  }

  private renderFrame(elapsed: number): void {
    // Existing render loop only; moving the lens does not alter eye contact, bones or gestures.
    const lens = this.lensTransition;
    if (lens) {
      const t = MathUtils.clamp((globalThis.performance.now() - lens.start) / 240, 0, 1);
      const ease = t * t * (3 - 2 * t);
      this.camera.zoom = MathUtils.lerp(lens.fromZoom, lens.toZoom, ease);
      this.camera.setViewOffset(lens.w, lens.h, MathUtils.lerp(lens.fromX, lens.toX, ease),
        MathUtils.lerp(lens.fromY, lens.toY, ease), lens.w, lens.h);
      if (t === 1) this.lensTransition = null;
    }
    const delta = Math.min(elapsed, 0.05);
    const state = this.controller.getState();
    const preset = getCharacterStatePreset(state);
    const motion = this.idleMotion.update(delta, preset.motion, Math.min(elapsed, .25));
    const gaze = this.gazeMotion.update(delta);
    const performance = this.performanceMotion.update(delta);
    const classic = this.expressiveMotion.update(elapsed, state);
    const stage = this.stageDirector.update(elapsed, state);
    const expressive = stage ?? classic;
    const attentionScale = this.stageDirector.attentionFactor;
    const ambientScale = this.stageDirector.ambientGazeScale;
    this.controller.setAmbientGaze(
      (gaze.offsetX * ambientScale + this.stageDirector.compositionalGazeX) * attentionScale,
      (gaze.offsetY * ambientScale + this.stageDirector.compositionalGazeY) * attentionScale,
      this.room.attending,
    );

    if (this.currentVRM) {
      const pose = this.room.update(document.hidden ? 0 : elapsed, state, expressive, this.stageDirector.motion);
      this.controller.update(delta, motion, performance, pose, stage !== null);
      this.currentVRM.update(delta);
    } else {
      this.placeholder.rotation.y = motion.swayAngle * 0.8;
      const lean = (expressive?.chestRoll ?? 0) + (expressive?.headRoll ?? 0) * 0.35;
      this.placeholderLean += (lean - this.placeholderLean) * (1 - Math.exp(-6.5 * delta));
      this.placeholder.rotation.z = this.placeholderLean;
      this.placeholder.position.y = this.cameraSettings.modelOffset + motion.breathOffset;
    }
    this.renderer.render(this.scene, this.camera);
    if (this.events.onStageFrame && stage && this.currentVRM && !document.hidden) this.sampleRenderedStage(this.currentVRM);
  }

  private sampleRenderedStage(vrm: VRM): void {
    const atMs = performance.now();
    if (atMs - this.lastStageSampleAt < 33) return;
    this.lastStageSampleAt = atMs;
    const angle = (node: Object3D | null, axis: "x" | "y" | "z"): number | null => {
      const radians = node?.rotation[axis];
      return radians === undefined || !Number.isFinite(radians) ? null : MathUtils.radToDeg(radians);
    };
    const humanoid = vrm.humanoid;
    this.events.onStageFrame?.({
      atMs, motion: this.stageDirector.motion,
      headYawDegrees: angle(humanoid.getNormalizedBoneNode(VRMHumanBoneName.Head), "y"),
      chestPitchDegrees: angle(humanoid.getNormalizedBoneNode(VRMHumanBoneName.Chest), "x"),
      leftElbowRollDegrees: angle(humanoid.getNormalizedBoneNode(VRMHumanBoneName.LeftLowerArm), "z"),
      rightElbowRollDegrees: angle(humanoid.getNormalizedBoneNode(VRMHumanBoneName.RightLowerArm), "z"),
    });
  }

  private readonly handleVisibilityChange = (): void => {
    this.frameRate.reset();
    if (document.hidden) this.cancelExpressiveMotion();
  };

  private readonly handlePointerMove = (event: PointerEvent): void => {
    const rect = this.container.getBoundingClientRect();
    const x = ((event.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1;
    const y = -(((event.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1);
    this.controller.setPointer(x, y);
  };

  private readonly handlePointerLeave = (): void => {
    this.controller.setPointer(0, 0);
  };

  private readonly handleReducedMotionChange = (event: MediaQueryListEvent): void => {
    if (this.reducedMotionMode === "system") this.applyReducedMotion(event.matches);
  };

  private applyReducedMotion(enabled: boolean): void {
    this.room.reduced = enabled;
    if (enabled && this.lensTransition) this.reframe();
    this.idleMotion.setReducedMotion(enabled);
    this.gazeMotion.setReducedMotion(enabled);
    this.performanceMotion.setReducedMotion(enabled);
    this.expressiveMotion.setReducedMotion(enabled);
    this.stageDirector.setReducedMotion(enabled);
    this.events.onReducedMotionChange(enabled, this.reducedMotionMode);
  }
}
