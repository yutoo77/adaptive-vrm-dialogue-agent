import type { CameraGestureKind, CameraObservation } from "./CameraGestureRouter";

export type CameraWorkerRequest =
  | { readonly type: "start"; readonly kind: CameraGestureKind; readonly bytes: ArrayBuffer }
  | { readonly type: "frame"; readonly bitmap: ImageBitmap; readonly frameId: number; readonly atMs: number };

export type CameraWorkerReply =
  | { readonly type: "ready" }
  | { readonly type: "error"; readonly frameId?: number }
  | {
    readonly type: "observation";
    readonly frameId: number;
    readonly observation: CameraObservation;
    readonly inferenceMs: number;
  };
