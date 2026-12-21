import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../test/themeTokens";

const styles = join(dirname(fileURLToPath(import.meta.url)), "../styles");
const css = readFileSync(
  join(styles, "partials/system-join-focus.css"),
  "utf8",
);
const imports = readFileSync(join(styles, "daw.css"), "utf8");

function rule(selector: string) {
  const start = css.indexOf(`${selector} {`);
  if (start < 0) return "";
  return css.slice(start, css.indexOf("}", start));
}

describe("Join sheet focus styles", () => {
  it("is loaded with the app styles", () => {
    expect(imports).toContain("./partials/system-join-focus.css");
  });

  it("draws no outline on the name row's programmatic landing", () => {
    expect(rule(".sys-join-row:focus")).toMatch(/outline:\s*none/);
  });

  const ring =
    /outline:\s*var\(--focus-ring-width\) solid var\((--[\w-]+)\)/.exec(css);

  it("rings the real controls in a neutral token, not the accent", () => {
    expect(ring?.[1]).toBe("--color-text-primary");
    expect(css).not.toContain("--color-accent");
  });

  it.each<ThemeName>(["light", "dark"])(
    "the control ring reaches 3:1 against the sheet surface in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      const ratio = contrastRatio(
        resolveToken(tokens, ring?.[1] ?? ""),
        resolveToken(tokens, "--color-bg-overlay"),
      );
      expect(ratio).toBeGreaterThanOrEqual(3);
    },
  );

  it("sets the disabled reason at body size in the footer", () => {
    expect(rule(".sys-join-footer .sys-join-reason")).toContain(
      "font-size: var(--font-size-body)",
    );
  });
});
