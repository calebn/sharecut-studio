import { describe, expect, it } from "vitest";
import { partial, rule } from "../../test/cssRules";

function coarseBlock(css: string): string {
  const start = css.indexOf(
    "@media (pointer: coarse) {\n  .sys-adv-switch::after",
  );
  expect(start).toBeGreaterThan(-1);
  const end = css.indexOf("\n}\n", start);
  return css.slice(start, end);
}

describe("advanced steps touch styles", () => {
  const css = partial("system.css");

  it("gives the switch a tap area of exactly the touch floor, centred whatever the border", () => {
    const block = coarseBlock(css);
    const after =
      /\.sys-adv-switch::after\s*\{([^}]*)\}/.exec(block)?.[1] ?? "";
    expect(after).toMatch(/box-sizing:\s*border-box/);
    expect(after).toMatch(/inline-size:\s*var\(--touch-min\)/);
    expect(after).toMatch(/block-size:\s*var\(--touch-min\)/);
    expect(after).toMatch(/inset-block-start:\s*50%/);
    expect(after).toMatch(/inset-inline-start:\s*50%/);
    expect(after).toMatch(
      /margin-block-start:\s*calc\(var\(--touch-min\) \/ -2\)/,
    );
    expect(after).toMatch(
      /margin-inline-start:\s*calc\(var\(--touch-min\) \/ -2\)/,
    );
    expect(after).not.toMatch(/inset-block:|inset-inline:/);
  });

  it("raises the Language field to the touch floor on a coarse pointer only", () => {
    expect(coarseBlock(css)).toMatch(
      /\.sys-adv-select[^{]*\{[^}]*min-block-size:\s*var\(--touch-min\)/s,
    );
    expect(rule(css, ".sys-adv-select")).toMatch(
      /min-block-size:\s*var\(--control-height\)/,
    );
  });

  it("keeps the visible switch 36 by 20 and the base rule free of a tap area", () => {
    const base = rule(css, ".sys-adv-switch");
    expect(base).toMatch(/inline-size:\s*2\.25rem/);
    expect(base).toMatch(/block-size:\s*1\.25rem/);
    expect(css).not.toMatch(/^\.sys-adv-switch::after/m);
  });
});
