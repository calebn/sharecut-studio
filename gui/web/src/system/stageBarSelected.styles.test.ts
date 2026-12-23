import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const partial = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../styles/partials/stage-bar-selected.css",
  ),
  "utf8",
);

const daw = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "../styles/daw.css"),
  "utf8",
);

function blockAt(css: string, open: number): string {
  let depth = 0;
  for (let i = css.indexOf("{", open); i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) return css.slice(open, i + 1);
  }
  return "";
}

/** Every `@media (forced-colors: active)` block in the selected stage tab partial. */
const forced = [...partial.matchAll(/@media \(forced-colors: active\)/g)]
  .map((m) => blockAt(partial, m.index))
  .join("\n");

describe("selected stage tab in forced colors (#6507)", () => {
  it("is loaded with the app styles", () => {
    expect(daw).toContain('@import "./partials/stage-bar-selected.css";');
  });

  it("underlines the current phone tab, which otherwise differs only by its accent ink", () => {
    expect(forced).toMatch(
      /\.sys-stage-bar--tabs \.sys-stage-tab\[data-current\][^{]*\{[^}]*border-block-end:\s*0\.1875rem solid (?:SelectedItem|Highlight)/,
    );
  });

  it("hides the accent bar, so only the system border shows", () => {
    expect(forced).toMatch(
      /:where\(\.sys-stage-bar--bar\) \.sys-stage-tab\[aria-selected="true"\]::after\s*\{[^}]*display:\s*none/,
    );
  });

  it("underlines the selected bar segment, whose raised surface and underline forced colors drop", () => {
    expect(forced).toMatch(
      /:where\(\.sys-stage-bar--bar\) \.sys-stage-tab\[aria-selected="true"\][^{]*\{[^}]*border-block-end:\s*0\.1875rem solid (?:SelectedItem|Highlight)/,
    );
  });
});
