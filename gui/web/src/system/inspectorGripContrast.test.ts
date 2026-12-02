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

const THEMES: readonly ThemeName[] = ["dark", "light", "light-auto"];
const css = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../styles/partials/system.css",
  ),
  "utf8",
);

type Rgb = readonly [number, number, number];

function rgb(hex: string): Rgb {
  const n = Number.parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function hex(c: Rgb): string {
  return `#${c.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
}

function over(top: string, bottom: string, alpha: number): string {
  const [a, b] = [rgb(top), rgb(bottom)];
  return hex(
    [0, 1, 2].map((i) => a[i] * alpha + b[i] * (1 - alpha)) as unknown as Rgb,
  );
}

function block(selector: string): string {
  const start = css.indexOf(`${selector} {`);
  if (start < 0) {
    throw new Error(`${selector} block not found`);
  }
  return css.slice(start, css.indexOf("\n}", start));
}

function gripBar(): { ink: string; alpha: number } {
  const match = block(".sys-inspector").match(
    /--sys-inspector-bar:\s*color-mix\(\s*in srgb,\s*var\((--[\w-]+)\)\s*([\d.]+)%,\s*transparent\s*\)/,
  );
  if (match == null) {
    throw new Error("--sys-inspector-bar is not a color-mix wash");
  }
  return { ink: match[1], alpha: Number.parseFloat(match[2]) / 100 };
}

function rest(theme: ThemeName) {
  const tokens = themeTokens(theme);
  const ground = resolveToken(tokens, "--color-bg-overlay");
  const { ink, alpha } = gripBar();
  return {
    ground,
    bar: over(resolveToken(tokens, ink), ground, alpha),
    hover: resolveToken(tokens, "--color-text-secondary"),
  };
}

describe("inspector sheet grip bar contrast (WCAG 1.4.11, issue 4947)", () => {
  it("sits on the opaque overlay sheet surface", () => {
    expect(block(".sys-sheet")).toMatch(
      /background:\s*var\(--color-bg-overlay\)/,
    );
  });

  it.each(THEMES)(
    "keeps the resting bar at 3:1 on the sheet in %s",
    (theme) => {
      const { bar, ground } = rest(theme);
      expect(contrastRatio(bar, ground)).toBeGreaterThanOrEqual(3);
    },
  );

  it.each(THEMES)(
    "keeps hover and drag visibly stronger than rest in %s",
    (theme) => {
      const { bar, hover } = rest(theme);
      expect(contrastRatio(hover, bar)).toBeGreaterThanOrEqual(1.3);
    },
  );

  it("paints hover and drag with the full text-secondary ink", () => {
    expect(
      block(".sys-inspector[data-dragging] .sys-inspector-grip-bar"),
    ).toMatch(/background:\s*var\(--color-text-secondary\)/);
    expect(css).toContain(
      ".sys-inspector-grip:hover .sys-inspector-grip-bar,\n.sys-inspector[data-dragging] .sys-inspector-grip-bar {",
    );
  });

  it("keeps ButtonText in forced colors", () => {
    const start = css.indexOf(
      "@media (forced-colors: active) {\n  .sys-inspector {",
    );
    expect(start).toBeGreaterThanOrEqual(0);
    expect(css.slice(start, start + 200)).toContain(
      "--sys-inspector-bar: ButtonText",
    );
  });
});
