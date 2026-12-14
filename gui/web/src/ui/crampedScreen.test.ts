import { afterEach, describe, expect, it, vi } from "vitest";
import { viewportRem } from "./crampedScreen";

describe("viewportRem", () => {
  afterEach(() => vi.restoreAllMocks());

  it("keeps the layout height while the software keyboard shrinks innerHeight", () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(320);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(
      640,
    );
    expect(viewportRem()).toBe(40);
  });
});
