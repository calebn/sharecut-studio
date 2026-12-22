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
  const at = css.indexOf(selector);
  if (at < 0) return "";
  const open = css.indexOf("{", at);
  return css.slice(open, css.indexOf("}", open));
}

describe("Join sheet focus styles", () => {
  it("is loaded with the app styles", () => {
    expect(imports).toContain("./partials/system-join-focus.css");
  });

  it("draws no outline on the name row's programmatic landing", () => {
    const row = rule(".sys-join-row:focus");
    expect(row).toMatch(/outline:\s*none/);
    expect(row).toMatch(/box-shadow:\s*none/);
    expect(css).toContain(".sys-join-row:focus-visible {");
  });

  const ring =
    /outline:\s*var\(--focus-ring-width\) solid var\((--[\w-]+)\)/.exec(css);

  it("rings the real controls in a neutral token, not the accent", () => {
    expect(ring?.[1]).toBe("--color-text-primary");
    expect(css).not.toContain("--color-accent-solid");
  });

  it.each<ThemeName>(["light", "dark"])(
    "the ring on the solid primary button reaches 3:1 against its fill in %s",
    (theme) => {
      const onSolid = /outline-color:\s*var\((--[\w-]+)\)/.exec(
        rule(".sys-join-footer .ui-control.primary:focus-visible"),
      );
      const tokens = themeTokens(theme);
      const ratio = contrastRatio(
        resolveToken(tokens, onSolid?.[1] ?? ""),
        resolveToken(tokens, "--color-accent-solid"),
      );
      expect(ratio).toBeGreaterThanOrEqual(3);
    },
  );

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
