import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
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
  const css = partial("system-wordlist.css");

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
    expect(remove).not.toMatch(/margin[^;]*-/);
    expect(coarseBlock(css)).toMatch(
      /\.sys-wordlist-row\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
  });

  it("raises the Show all and Try again button to the touch floor on a coarse pointer", () => {
    expect(coarseBlock(css)).toMatch(
      /\.sys-wordlist-more,\s*\.sys-wordlist-apply\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
  });

  it("raises Apply to transcript to the touch floor on a coarse pointer", () => {
    expect(coarseBlock(css)).toMatch(
      /\.sys-wordlist-apply\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
  });

  it("raises the search, sort and Clear search to the touch floor and stops iOS zoom", () => {
    const block = coarseBlock(css);
    expect(block).toMatch(
      /\.sys-wordlist-search input,\s*\.sys-wordlist-sort select,\s*\.sys-wordlist-clear\s*\{[^}]*min-block-size:\s*var\(--touch-min\)/,
    );
    expect(block).toMatch(
      /\.sys-wordlist-search input,\s*\.sys-wordlist-sort select\s*\{[^}]*font-size:\s*var\(--font-size-field\)/,
    );
  });

  it("takes an empty status row out of the list's gap while keeping it mounted", () => {
    const block =
      /\.sys-wordlist-feedback:not\(:has\(\.sys-wordlist-clear\)\):has\(\s*\.sys-wordlist-count:empty\s*\)\s*\{([^}]*)\}/.exec(
        css,
      )?.[1];
    expect(block).toMatch(/position:\s*absolute/);
    expect(block).not.toMatch(/display:\s*none|visibility:\s*hidden/);
  });

  it("lets a long word wrap instead of cutting it short", () => {
    expect(rule(css, ".sys-wordlist-text")).toMatch(
      /overflow-wrap:\s*anywhere/,
    );
    expect(rule(css, ".sys-wordlist-text")).toMatch(/min-inline-size:\s*0/);
    expect(css).not.toMatch(/\.sys-wordlist[^{]*\{[^}]*text-overflow/);
  });

  it("uses only spacing tokens that tokens.css defines", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const tokens = readFileSync(
      join(here, "../../styles/theme/tokens.css"),
      "utf8",
    );
    const used = new Set(
      [...css.matchAll(/var\((--space-\d+)\)/g)].map((m) => m[1]!),
    );
    expect(used.size).toBeGreaterThan(0);
    for (const name of used) expect(tokens).toContain(`${name}:`);
  });
});
