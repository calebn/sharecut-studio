import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const partials = join(
  dirname(fileURLToPath(import.meta.url)),
  "../styles/partials",
);
const models = readFileSync(join(partials, "models.css"), "utf8");

function blockAt(css: string, open: number): string {
  let depth = 0;
  for (let i = css.indexOf("{", open); i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) return css.slice(open, i + 1);
  }
  return "";
}

const coarseOpen = models.indexOf("@media (pointer: coarse)");
const coarse = coarseOpen < 0 ? "" : blockAt(models, coarseOpen);
const LARGE_TEXT = /@container [\w-]+ \(max-width:\s*(\d+(?:\.\d+)?)rem\)/;
const largeMatch = LARGE_TEXT.exec(models);
const largeText = largeMatch ? blockAt(models, largeMatch.index) : "";

describe("Models sheet Whisper size picker at touch widths (#4025)", () => {
  it("lets Fast, Balanced and Best share one 390px row at a coarse pointer", () => {
    const basis = /flex:\s*1 1 (\d+(?:\.\d+)?)rem/.exec(coarse);
    expect(basis).not.toBeNull();
    expect(Number(basis?.[1])).toBeLessThanOrEqual(5.5);
  });

  it("wraps the sizes only under a rem container query, never a media query", () => {
    expect(largeText).not.toBe("");
    expect(largeText).toMatch(
      /\.sys-need-extra \.ui-segmented\s*\{[^}]*flex-wrap:\s*wrap/,
    );
    expect(largeText).toMatch(
      /\.ui-control\s*\{[^}]*flex:\s*1 1 (?:[89]|\d\d)\d*(?:\.\d+)?rem/,
    );
    expect(Number(largeMatch?.[1])).toBeGreaterThanOrEqual(390 / 32);
    expect(Number(largeMatch?.[1])).toBeLessThan(390 / 16);
    expect(coarse).not.toMatch(/flex-wrap:\s*wrap/);
  });

  it("scopes the wrap to the picker's own named container, not the sheet slot", () => {
    expect(models).toMatch(
      /\.sys-need-extra\s*\{[^}]*container:\s*need-extra\s*\/\s*inline-size/,
    );
    expect(largeMatch?.[0]).toMatch(/@container need-extra /);
    expect(models).not.toMatch(/@container sheet-slot/);
  });

  it("marks the selected size with an accent underline, and a border in forced colors", () => {
    const rules = [
      ...models.matchAll(
        /\.sys-need-extra \.ui-control\[aria-pressed="true"\]\s*\{([^}]*)\}/g,
      ),
    ].map((m) => m[1]);
    expect(rules.join("\n")).toMatch(
      /box-shadow:\s*inset 0 -0\.1875rem 0 0 var\(--color-accent\)/,
    );
    const forcedOpen = models.indexOf("@media (forced-colors: active)");
    expect(forcedOpen).toBeGreaterThanOrEqual(0);
    expect(blockAt(models, forcedOpen)).toMatch(
      /\.sys-need-extra \.ui-control\[aria-pressed="true"\]\s*\{[^}]*border-block-end:\s*0?\.1875rem solid (?:SelectedItem|Highlight)/,
    );
  });

  it("keeps Fast, Balanced and Best on one row above the narrow container threshold", () => {
    expect(models).toMatch(
      /\.sys-need-extra \.ui-segmented\s*\{[^}]*flex-wrap:\s*nowrap/,
    );
  });
});
