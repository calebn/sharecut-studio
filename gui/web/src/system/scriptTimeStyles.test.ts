import { describe, expect, it } from "vitest";
import { cssRules, partial } from "../test/cssRules";

describe("Script turn times", () => {
  it("are drawn on every turn at every size, not only on hover or focus", () => {
    const hiding = cssRules(partial("system.css")).filter(
      (r) =>
        r.selectors.includes(".sys-script-time") &&
        /opacity:\s*0\b/.test(r.body),
    );
    expect(hiding).toEqual([]);
  });
});
