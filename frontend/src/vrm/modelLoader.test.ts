import { describe, expect, it } from "vitest";
import { createVRMLoadingPolicy, ModelLoadError } from "./modelLoader";

describe("standalone VRM asset boundary", () => {
  it("accepts the built-in same-origin model path", () => {
    const modelPath = "/models/private/character.vrm";
    const policy = createVRMLoadingPolicy(modelPath);
    expect(policy.manager.resolveURL(modelPath)).toBe(modelPath);
    expect(policy.hasRejectedResource()).toBe(false);
  });

  it("accepts the object URL from the file picker and GLB embedded resources", () => {
    const modelUrl = "blob:http://localhost/selected-model";
    const policy = createVRMLoadingPolicy(modelUrl);
    for (const url of [modelUrl, "blob:http://localhost/embedded-texture", "data:image/png;base64,AA=="]) {
      expect(policy.manager.resolveURL(url)).toBe(url);
    }
    expect(policy.hasRejectedResource()).toBe(false);
  });

  it("rejects separate resource files and remembers the rejection", () => {
    const policy = createVRMLoadingPolicy("/models/private/character.vrm");
    expect(() => policy.manager.resolveURL("/models/private/texture.png")).toThrow(ModelLoadError);
    expect(() => policy.manager.resolveURL("https://example.invalid/texture.png")).toThrow(ModelLoadError);
    expect(policy.hasRejectedResource()).toBe(true);
  });

  it("does not accept a remote entry point", () => {
    for (const url of ["https://example.invalid/model.vrm", "//example.invalid/model.vrm"]) {
      expect(() => createVRMLoadingPolicy(url)).toThrow(ModelLoadError);
    }
  });
});
