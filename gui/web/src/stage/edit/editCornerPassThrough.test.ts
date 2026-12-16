import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/*
 * jsdom applies no stylesheet, so the corner's pass-through is pinned in the
 * CSS text (the browser side is e2e/phone-corner-pass-through.spec.ts).
 */
const dir = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(
  join(dir, "../../styles/partials/stage-edit.css"),
  "utf8",
);

/** The declaration block of the rule whose selector is exactly `selector`. */
function block(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\>]/g, "\\$&");
  const match = new RegExp(
    `(?:^|\\})\\s*${escaped}\\s*\\{([^}]*)\\}`,
    "m",
  ).exec(css);
  if (!match) throw new Error(`no rule for ${selector}`);
  return match[1]!;
}

describe("the phone Edit corner's blank panel", () => {
  it("passes a tap through on the phone's floating corner", () => {
    expect(block(".phone-edit-lanes > .edit-corner")).toMatch(
      /pointer-events:\s*none;/,
    );
  });

  it("gives the buttons and the coach bubble their taps back", () => {
    expect(
      block(
        ".phone-edit-lanes > .edit-corner :is(.edit-corner-btn, .sys-coach-tip)",
      ),
    ).toMatch(/pointer-events:\s*auto;/);
  });

  it("passes a tap through on a touch tablet's corner and keeps its buttons", () => {
    expect(block(".edit-timeline-col > .edit-corner")).toMatch(
      /pointer-events:\s*none;/,
    );
    expect(
      block(
        ".edit-timeline-col > .edit-corner :is(.edit-corner-btn, .sys-coach-tip)",
      ),
    ).toMatch(/pointer-events:\s*auto;/);
  });

  it("leaves the desktop and Tools sheet corners as they were", () => {
    expect(block(".edit-corner")).not.toMatch(/pointer-events/);
    expect(block(".tools-sheet .edit-corner")).not.toMatch(/pointer-events/);
  });
});
