import { describe, expect, it } from "vitest";
import { partial, rule } from "../../test/cssRules";

function coarseBlock(css: string): string {
  const match =
    /@media\s*\(pointer:\s*coarse\)\s*\{(?:(?!@media)[\s\S])*?\.sys-wordlist-remove[\s\S]*?\n\}/.exec(
      css,
    );
  expect(match).not.toBeNull();
  return match?.[0] ?? "";
}

describe("word list touch styles", () => {
  const css = partial("system.css");

  it("keeps Remove at 24 px for a fine pointer", () => {
    const base = rule(css, ".sys-wordlist-remove");
    expect(base).toMatch(/inline-size:\s*1\.5rem/);
    expect(base).toMatch(/block-size:\s*1\.5rem/);
  });

  it("raises Remove to the touch floor on a coarse pointer", () => {
    const block = coarseBlock(css);
    const remove = /\.sys-wordlist-remove\s*\{([^}]*)\}/.exec(block)?.[1] ?? "";
    expect(remove).toMatch(/inline-size:\s*var\(--touch-min\)/);
    expect(remove).toMatch(/block-size:\s*var\(--touch-min\)/);
    expect(remove).toMatch(/min-inline-size:\s*var\(--touch-min\)/);
    expect(remove).toMatch(
      /margin-block:\s*calc\(\(1\.5rem - var\(--touch-min\)\) \/ 2\)/,
    );
    expect(remove).toMatch(
      /margin-inline:\s*calc\(\(1\.5rem - var\(--touch-min\)\) \/ 2\) 0/,
    );
  });

  it("raises the Show all and Try again button to the touch floor on a coarse pointer", () => {
    expect(coarseBlock(css)).toMatch(
      /\.sys-wordlist-more\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
  });

  it("lets a long word wrap instead of cutting it short", () => {
    expect(rule(css, ".sys-wordlist-text")).toMatch(
      /overflow-wrap:\s*anywhere/,
    );
    expect(rule(css, ".sys-wordlist-text")).toMatch(/min-inline-size:\s*0/);
    expect(css).not.toMatch(/\.sys-wordlist[^{]*\{[^}]*text-overflow/);
  });
});
