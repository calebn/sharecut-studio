import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../styles/partials/bottom-sheet.css",
  ),
  "utf8",
);

interface Rule {
  selectors: string[];
  body: string;
}

const allRules: Rule[] = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(
  (m) => ({
    selectors: (m[1] ?? "")
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .split(",")
      .map((s) => s.trim()),
    body: m[2] ?? "",
  }),
);

function rules(selector: string): string[] {
  return allRules
    .filter((r) => r.selectors.includes(selector))
    .map((r) => r.body);
}

const TIGHT_HEADER = ".bottom-sheet[data-tight] .bottom-sheet-header";
const TIGHT_TITLE = ".bottom-sheet[data-tight] .bottom-sheet-title";

describe("bottom sheet header at large text", () => {
  it("wraps the header for every sheet and unwraps it only for a drawer that hid its buttons", () => {
    const base = rules(".bottom-sheet-header");
    expect(base.filter((d) => /flex-wrap:\s*wrap;/.test(d))).toHaveLength(1);
    expect(base.some((d) => /nowrap/.test(d))).toBe(false);
    const tight = rules(TIGHT_HEADER);
    expect(tight).toHaveLength(1);
    expect(tight[0]).toMatch(/flex-wrap:\s*nowrap;/);
    const unwrapped = allRules.filter((r) =>
      /flex-wrap:\s*nowrap/.test(r.body),
    );
    const headerRules = unwrapped.filter((r) =>
      r.selectors.some((s) => s.includes("bottom-sheet-header")),
    );
    expect(headerRules.length).toBeGreaterThan(0);
    for (const r of headerRules) {
      expect(r.selectors.every((s) => s.includes("[data-tight]"))).toBe(true);
    }
  });

  it("keeps the title's own row by default and gives it a zero basis only when tight", () => {
    const base = rules(".bottom-sheet-title");
    expect(base).toHaveLength(1);
    expect(base[0]).toMatch(/flex:\s*1 1 8rem;/);
    const tight = rules(TIGHT_TITLE);
    expect(tight).toHaveLength(1);
    expect(tight[0]).toMatch(/flex:\s*1 1 0;/);
  });

  it("lets the lift over the header outrank the viewport-pan top, in specificity and in order", () => {
    const lift =
      "html .bottom-sheet-root:has(> .bottom-sheet[data-over-header])";
    expect(rules(lift)).toHaveLength(1);
    const pan =
      'html[data-viewport-pan][data-shell="phone"] .bottom-sheet-root';
    expect(css.indexOf(lift)).toBeGreaterThan(css.indexOf(pan));
    const specificity = (selector: string) => {
      const attrs = (selector.match(/\[[^\]]*\]/g) ?? []).length;
      const classes = (selector.match(/\.[\w-]+/g) ?? []).length;
      const elements = (selector.match(/(?:^|\s)[a-z]+/g) ?? []).length;
      return [attrs + classes, elements];
    };
    const [liftWeight = 0, liftTags = 0] = specificity(lift);
    const [panWeight = 0, panTags = 0] = specificity(pan);
    expect(liftWeight * 100 + liftTags).toBeGreaterThanOrEqual(
      panWeight * 100 + panTags,
    );
  });
});
