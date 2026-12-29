import { beforeEach, describe, expect, it, vi } from "vitest";
import { blockStorage } from "../test/blockStorage";
import {
  _resetKeymapOverridesForTests,
  getKeymapOverride,
  setKeymapOverride,
} from "./remaps";

const KEY = "sharecut.keymap.overrides";
const stored = () => JSON.parse(localStorage.getItem(KEY) ?? "{}") as unknown;

describe("keymap remaps", () => {
  beforeEach(() => _resetKeymapOverridesForTests());

  it("reset removes the stored remaps", () => {
    localStorage.setItem(KEY, JSON.stringify({ "view.fit": ["B"] }));
    _resetKeymapOverridesForTests();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("reset does not throw when storage is blocked", () => {
    blockStorage();
    try {
      expect(() => _resetKeymapOverridesForTests()).not.toThrow();
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("drops saved remaps for the removed focus.* and layout.* commands", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({
        "focus.timeline": ["G"],
        "focus.cycle": ["F"],
        "layout.text": ["Y"],
        "view.fit": ["B"],
      }),
    );
    expect(getKeymapOverride("focus.timeline")).toBeUndefined();
    expect(getKeymapOverride("focus.cycle")).toBeUndefined();
    expect(getKeymapOverride("layout.text")).toBeUndefined();
    expect(getKeymapOverride("view.fit")).toEqual(["B"]);
    expect(stored()).toEqual({ "view.fit": ["B"] });
  });

  it("drops saved remaps for the removed tool and comment-mode commands", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({
        "tool.select": ["B"],
        "tool.blade": ["X"],
        "review.toggleCommentMode": ["N"],
        "review.exitCommentMode": ["Q"],
        "view.fit": ["F"],
      }),
    );
    for (const id of [
      "tool.select",
      "tool.blade",
      "review.toggleCommentMode",
      "review.exitCommentMode",
    ])
      expect(getKeymapOverride(id)).toBeUndefined();
    expect(getKeymapOverride("view.fit")).toEqual(["F"]);
    expect(stored()).toEqual({ "view.fit": ["F"] });
  });

  it("moves a saved track mute remap onto the Mute row", () => {
    localStorage.setItem(KEY, JSON.stringify({ "track.muteToggle": ["N"] }));
    expect(getKeymapOverride("edit.mute")).toEqual(["N"]);
    expect(stored()).toEqual({ "edit.mute": ["N"] });
  });

  it("keeps a Mute remap already saved over the migrated one", () => {
    localStorage.setItem(
      KEY,
      JSON.stringify({ "track.muteToggle": ["N"], "edit.mute": ["Y"] }),
    );
    expect(getKeymapOverride("edit.mute")).toEqual(["Y"]);
  });

  it("leaves a map without renamed ids untouched", () => {
    localStorage.setItem(KEY, JSON.stringify({ "view.fit": ["B"] }));
    expect(getKeymapOverride("view.fit")).toEqual(["B"]);
  });

  it.each(["null", "[]", "42", '"x"', "{not json"])(
    "treats a stored %s as no remaps",
    (raw) => {
      localStorage.setItem(KEY, raw);
      expect(getKeymapOverride("view.fit")).toBeUndefined();
      expect(getKeymapOverride("layout.timeline")).toBeUndefined();
    },
  );

  it("keeps a remap that another window saved meanwhile", () => {
    setKeymapOverride("edit.split", ["W"]);
    const elsewhere = JSON.stringify({ "edit.mute": ["Q"] });
    localStorage.setItem(KEY, elsewhere);
    setKeymapOverride("view.fit", ["B"]);
    expect(stored()).toEqual({ "edit.mute": ["Q"], "view.fit": ["B"] });
    localStorage.setItem(KEY, elsewhere);
    window.dispatchEvent(new StorageEvent("storage", { key: KEY }));
    expect(getKeymapOverride("view.fit")).toBeUndefined();
  });

  it("keeps a remap the browser refused to save when the next one is made", () => {
    localStorage.setItem(KEY, JSON.stringify({ "edit.mute": ["Q"] }));
    const refuse = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("full");
      });
    setKeymapOverride("edit.split", ["W"]);
    refuse.mockRestore();
    setKeymapOverride("view.fit", ["B"]);
    expect(stored()).toEqual({
      "edit.mute": ["Q"],
      "edit.split": ["W"],
      "view.fit": ["B"],
    });
  });
});
