import { describe, expect, it } from "vitest";
import { isImeKey } from "./imeKey";

describe("isImeKey", () => {
  it.each([
    ["a composing key", { key: "Enter", isComposing: true }, true],
    ["Safari's own code", { key: "Enter", keyCode: 229 }, true],
    ["a plain key", { key: "Enter", keyCode: 13 }, false],
  ])("reads %s", (_name, init, expected) => {
    expect(isImeKey(new KeyboardEvent("keydown", init))).toBe(expected);
  });
});
