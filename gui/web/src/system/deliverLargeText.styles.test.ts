import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const partials = join(
  dirname(fileURLToPath(import.meta.url)),
  "../styles/partials",
);
const read = (name: string) => readFileSync(join(partials, name), "utf8");
const ui = read("ui.css");
const stage = read("deliver-stage.css");
const feed = read("deliver-feed.css");

const LARGE_TEXT = /@container dv-stage \(max-width:\s*(\d+(?:\.\d+)?)rem\)/;

function blockAt(css: string, open: number): string {
  let depth = 0;
  for (let i = css.indexOf("{", open); i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) return css.slice(open, i + 1);
  }
  return "";
}

const largeText = (() => {
  const match = LARGE_TEXT.exec(stage);
  return match ? blockAt(stage, match.index) : "";
})();
const outsideLargeText = stage.replace(largeText, "");

describe("Deliver page at 200 to 300% text (#3787)", () => {
  it("keys the large-text rules to a named container whose threshold sits between 100% and 200% text on a phone", () => {
    const rem = Number(LARGE_TEXT.exec(stage)?.[1]);
    expect(largeText).not.toBe("");
    expect(stage).toMatch(/container:\s*dv-stage\s*\/\s*inline-size/);
    expect(rem).toBeGreaterThanOrEqual(390 / 32);
    expect(rem).toBeLessThan(320 / 16);
  });

  it("changes nothing outside large text", () => {
    expect(outsideLargeText).not.toMatch(/\.dv-page[^{}]*\{[^}]*flex-wrap/);
    expect(outsideLargeText).not.toMatch(/\.dv-page[^{]*\.fd-value/);
    expect(ui).not.toMatch(/\.ui-segmented\s*\{[^}]*flex-wrap/);
    expect(feed).not.toMatch(/min\((?:8|5\.5|14)rem,\s*(?:40|100)%\)/);
  });

  it("keeps pre-wrap on the value and the touch minimum on controls", () => {
    expect(largeText).not.toMatch(/\.fd-value[^{]*\{[^}]*white-space/);
    expect(largeText).not.toMatch(/\.ui-control[^{]*\{[^}]*min-inline-size/);
  });

  it("lets an exported file's name drop under its tile instead of squeezing it", () => {
    expect(largeText).toMatch(
      /\.dv-page \.dv-file-text\s*\{[^}]*flex:\s*1 1 8rem;[^}]*grid-template-columns:\s*minmax\(0, 1fr\)/,
    );
  });

  it("restores the touch minimum width on segmented field choices under coarse pointer", () => {
    const coarse = stage.slice(stage.indexOf("@media (pointer: coarse)"));
    const coarseBlock = blockAt(coarse, 0);
    expect(coarseBlock).toMatch(
      /\.dv-field\s+\.ui-segmented\s*>\s*\*\s*\{[^}]*min-inline-size:\s*var\(--touch-min\)/,
    );
  });

  it("wraps the segmented track and the setup fields at large text", () => {
    expect(largeText).toMatch(/\.ui-segmented\s*\{[^}]*flex-wrap:\s*wrap/);
    expect(largeText).toMatch(
      /\.fd-setup-field\.ui-field\s*\{[^}]*flex:\s*1 1 min\(14rem,\s*100%\)/,
    );
  });

  it("widens the toast dock into the Export dock's gutter only at large text", () => {
    expect(largeText).toMatch(
      /\.dv-stage \.sys-toast-dock\s*\{[^}]*inline-size:\s*100%/,
    );
    expect(largeText).toMatch(
      /\.dv-foot > \.sys-toast-dock\s*\{[^}]*margin-inline:\s*calc\(var\(--space-3\) - var\(--space-5\)\)/,
    );
    expect(outsideLargeText).not.toContain("sys-toast-dock");
  });

  it("scrolls the toast message and note, not its Undo and Dismiss row", () => {
    const toast = blockAt(ui, ui.indexOf(".ui-toast-region--app .ui-toast {"));
    expect(toast).not.toMatch(/overflow/);
    const cap = /30svh/;
    const message = blockAt(ui, ui.indexOf(".ui-toast-message {"));
    expect(message).toMatch(cap);
    expect(message).toMatch(/overflow-y:\s*auto/);
    expect(message).toMatch(/overflow-wrap:\s*anywhere/);
    const note = blockAt(ui, ui.indexOf(".ui-toast-note {"));
    expect(note).toMatch(/overflow-y:\s*auto/);
  });
});
