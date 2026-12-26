import { describe, expect, it } from "vitest";
import { partial } from "../test/cssRules";

describe("video copies touch styles", () => {
  it("raises every button in the list to the touch floor on a coarse pointer", () => {
    const css = partial("video-copies.css");
    const coarse =
      /@media\s*\(pointer:\s*coarse\)\s*\{\s*\.video-copies \.ui-control\s*\{([^}]*)\}/.exec(
        css,
      )?.[1] ?? "";
    expect(coarse).toMatch(/min-block-size:\s*var\(--touch-min\)/);
    expect(coarse).toMatch(/min-inline-size:\s*var\(--touch-min\)/);
  });
});
