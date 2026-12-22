import { describe, expect, it } from "vitest";
import { displayShortcutFor } from "../keymap/registry";
import { formatDisplayFromAria } from "../keymap/shortcutDisplay";
import { capsOf, chordLabel, hintOf, verbOf } from "./verbDisplay";

describe("capsOf", () => {
  it("shows the Apple modifiers on Apple platforms", () => {
    expect(capsOf({ key: "Z", mod: true, shift: true }, true)).toEqual([
      "⌘",
      "⇧",
      "Z",
    ]);
    expect(capsOf({ key: "K", alt: true }, true)).toEqual(["⌥", "K"]);
  });

  it("shows Ctrl and Alt elsewhere", () => {
    expect(capsOf({ key: "Z", mod: true }, false)).toEqual(["Ctrl", "Z"]);
    expect(capsOf({ key: "K", alt: true }, false)).toEqual(["Alt", "K"]);
  });

  it("names the special keys", () => {
    expect(capsOf({ key: "Backspace" }, false)).toEqual(["⌫"]);
    expect(capsOf({ key: "Enter", shift: true }, false)).toEqual(["⇧", "↵"]);
    expect(capsOf({ key: "ArrowUp" }, false)).toEqual(["↑"]);
    expect(capsOf({ key: "Space" }, false)).toEqual(["Space"]);
  });
});

describe("hintOf", () => {
  it("writes the first chord as a tooltip suffix", () => {
    expect(hintOf(verbOf("play"))).toBe(" (Space)");
  });

  it("is empty for a verb with no key", () => {
    expect(hintOf(verbOf("invite"))).toBe("");
  });
});

describe("verbOf", () => {
  it("returns the row by id", () => {
    expect(verbOf("cut").label).toBe("Cut");
  });

  it("throws on an unknown id", () => {
    expect(() => verbOf("nope" as never)).toThrow("Unknown verb nope");
  });
});

describe("one shortcut notation (#6510 ONB-06)", () => {
  it("writes a chord as the palette and menus do", () => {
    expect(chordLabel({ key: "Z", mod: true }, false)).toBe("Ctrl+Z");
    expect(chordLabel({ key: "Z", mod: true, shift: true }, false)).toBe(
      "Ctrl+Shift+Z",
    );
    expect(chordLabel({ key: "Z", mod: true, shift: true }, true)).toBe("⌘⇧Z");
    expect(chordLabel({ key: "Space" }, false)).toBe("Space");
    expect(chordLabel({ key: "/" }, false)).toBe("/");
    expect(chordLabel({ key: "Backspace" }, false)).toBe("Backspace");
    expect(chordLabel({ key: "Enter", shift: true }, false)).toBe(
      "Shift+Enter",
    );
    expect(chordLabel({ key: "ArrowUp", alt: true }, false)).toBe("Alt+↑");
  });

  it("matches the palette's form for the same command", () => {
    expect(hintOf(verbOf("undo"))).toBe(
      ` (${displayShortcutFor("history.undo")})`,
    );
  });

  it("turns an aria chord into the display form", () => {
    expect(formatDisplayFromAria("Control+Shift+A", false)).toBe(
      "Ctrl+Shift+A",
    );
    expect(formatDisplayFromAria("Meta+A", true)).toBe("⌘A");
    expect(formatDisplayFromAria("Control+X", true)).toBe("⌃X");
    expect(formatDisplayFromAria("Shift+Space", false)).toBe("Shift+Space");
  });
});
