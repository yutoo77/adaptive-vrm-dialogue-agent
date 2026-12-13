import { describe, expect, it } from "vitest";
import { memoryMode, selectMemoryMode } from "./MemoryMode";

describe("saved everyday memory flags", () => {
  for (const use of [false, true]) for (const auto of [false, true]) for (const suggest of [false, true]) {
    it(`reads use=${use}, auto=${auto}, suggestions=${suggest} without normalising unrelated choices`, () => {
      const original = Object.freeze({ use, auto, suggest });
      const mode = memoryMode(original);
      expect(mode.selected).toBe(auto ? "auto" : suggest ? "suggest" : "manual");
      expect(selectMemoryMode(original, mode.selected)).toBe(original);
      expect(mode.summary.includes("休止")).toBe(!use && auto);
      if (!use && auto) expect(mode.note).toContain(suggest ? "候補" : "自分で登録");
      expect(selectMemoryMode(original, "auto")).toEqual({ use, auto: use || auto, suggest });
      expect(selectMemoryMode(original, "manual")).toEqual({ use, auto: false, suggest: false });
      expect(selectMemoryMode(original, "suggest")).toEqual({ use, auto: false, suggest: true });
    });
  }
});
