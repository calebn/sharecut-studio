import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const partials = join(
  dirname(fileURLToPath(import.meta.url)),
  "../styles/partials",
);
const system = readFileSync(join(partials, "system.css"), "utf8");
const selectedPartial = readFileSync(
  join(partials, "stage-bar-selected.css"),
  "utf8",
);

const SELECTED = String.raw`:where\(\.sys-stage-bar--bar\) \.sys-stage-tab\[aria-selected="true"\]`;
const rule = (css: string, selector: string) =>
  new RegExp(`(?:^|\\n)${selector}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? "";

describe("selected desktop stage segment (spec-edit.md, #6507)", () => {
  it("sits on a raised surface, with no accent ring", () => {
    const selected = rule(system, SELECTED);
    expect(selected).toMatch(/background:\s*var\(--color-bg-raised\)/);
    expect(selected).toMatch(/box-shadow:\s*var\(--shadow-raised\)/);
    expect(selected).not.toMatch(/inset 0 0 0 1px/);
  });

  it("has a 2 px accent underline along its bottom edge", () => {
    const underline = rule(selectedPartial, `${SELECTED}::after`);
    expect(underline).toMatch(/position:\s*absolute/);
    expect(underline).toMatch(/inset-block-end:\s*0/);
    expect(underline).toMatch(/block-size:\s*0\.125rem/);
    expect(underline).toMatch(/background:\s*var\(--color-accent\)/);
  });
});
