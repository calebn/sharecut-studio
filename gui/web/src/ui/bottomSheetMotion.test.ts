import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { partial, rules } from "../test/cssRules";

const here = dirname(fileURLToPath(import.meta.url));

function noPreferenceBlocks(css: string): string[] {
  const blocks: string[] = [];
  const open = /@media \(prefers-reduced-motion: no-preference\) \{/g;
  for (const match of css.matchAll(open)) {
    let depth = 1;
    let at = match.index + match[0].length;
    const start = at;
    while (depth > 0 && at < css.length) {
      const ch = css[at];
      if (ch === "{") depth += 1;
      if (ch === "}") depth -= 1;
      at += 1;
    }
    blocks.push(css.slice(start, at - 1));
  }
  return blocks;
}

function withoutNoPreference(css: string): string {
  let rest = css;
  for (const block of noPreferenceBlocks(css)) rest = rest.replace(block, "");
  return rest;
}

describe("bottom sheet height motion", () => {
  const css = partial("bottom-sheet.css");
  const block = noPreferenceBlocks(css).find((b) =>
    b.includes("[data-detent-motion]"),
  );

  it("eases the height under no-preference, on the detent-motion attribute only", () => {
    expect(block).toBeDefined();
    const match = /([^{}]*\[data-detent-motion\][^{}]*)\{([^}]*)\}/.exec(
      block ?? "",
    );
    expect(match?.[1]?.trim()).toBe(
      ".bottom-sheet[data-detent-motion]:not([data-drawer-motion])",
    );
    expect(match?.[2]).toMatch(
      /transition:\s*height var\(--motion-state\) var\(--motion-ease-out\)/,
    );
  });

  it("declares no height transition outside the no-preference block", () => {
    const rest = withoutNoPreference(css);
    for (const [selector, body] of rules(rest)) {
      if (/transition/.test(body)) expect(body, selector).not.toMatch(/height/);
    }
    expect(rest).not.toMatch(/transition:[^;]*height/);
  });

  it("puts no transition on the sheet or its detent classes at rest", () => {
    for (const [selector, body] of rules(withoutNoPreference(css))) {
      if (/^\.bottom-sheet(--half|--full)?(:|$)/.test(selector))
        expect(body, selector).not.toMatch(/transition/);
    }
  });

  it("keeps the settle transition's transform first for useDrawerSwipe", () => {
    expect(css).toMatch(
      /\[data-drawer-motion="settle"\] \{\s*transition:\s*transform/,
    );
  });

  it("clears the attribute on pointerdown and in rest()", () => {
    const source = readFileSync(join(here, "useDrawerSwipe.ts"), "utf8");
    expect(source).toMatch(
      /export const DETENT_MOTION_ATTR = "data-detent-motion"/,
    );
    const rest = /function rest\([^)]*\)[^{]*\{([\s\S]*?)\n\}/.exec(
      source,
    )?.[1];
    expect(rest).toContain("DETENT_MOTION_ATTR");
    const down = /onPointerDown\(event\) \{([\s\S]*?)\n    \},/.exec(
      source,
    )?.[1];
    expect(down).toContain("DETENT_MOTION_ATTR");
    expect(down?.indexOf("DETENT_MOTION_ATTR")).toBeLessThan(
      down?.indexOf("detentHeights(") ?? 0,
    );
  });
});
