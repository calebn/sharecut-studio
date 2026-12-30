import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const partials = join(dirname(fileURLToPath(import.meta.url)), "partials");
const read = (name: string) => readFileSync(join(partials, name), "utf8");

function ruleBody(source: string, selector: string): string {
  const index = source.indexOf(selector);
  if (index === -1) return "";
  const open = source.indexOf("{", index);
  const close = source.indexOf("}", open);
  return open === -1 || close === -1 ? "" : source.slice(open + 1, close);
}

describe("Deliver layout and empty-state spacing styles", () => {
  it("stacks Readiness cards in a single column and adds rail scroll padding", () => {
    const rail = read("deliver-rail.css");
    expect(ruleBody(rail, ".dv-wide .dv-rail-list")).toMatch(
      /scroll-padding-block:\s*var\(--space-4\)/,
    );
    expect(ruleBody(rail, ".dv-wide .dv-readiness-list")).toMatch(
      /grid-template-columns:\s*minmax\(0,\s*1fr\)/,
    );
  });

  it("gives the phone Deliver footer and export dock a surface and top divider above scrolled content", () => {
    const stage = read("deliver-stage.css");
    const foot = ruleBody(stage, '.dv-stage[data-layout="phone"] .dv-foot');
    expect(foot).toMatch(/border-block-start:\s*1px solid/);
    expect(foot).toMatch(/background:\s*var\(--color-bg-surface\)/);

    const page = read("deliver-page.css");
    const dock = ruleBody(page, ".dv-dock");
    expect(dock).toMatch(/border-block-start:\s*1px solid/);
    expect(dock).toMatch(/background:\s*var\(--color-bg-surface\)/);
  });

  it("separates inline empty-state hint text from action children with flex gap", () => {
    const uiField = read("ui-field.css");
    const action = ruleBody(
      uiField,
      ".ui-empty-state:is(.ui-empty-state--action, :has(button, a))",
    );
    expect(action).toMatch(/display:\s*flex/);
    expect(action).toMatch(/gap:\s*var\(--space-1\)\s+var\(--space-3\)/);
  });
});
