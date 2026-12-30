import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { at } from "../test/at";
import { systemCss } from "../test/systemCss";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../test/themeTokens";

const THEMES: readonly ThemeName[] = ["dark", "light", "light-auto"];
const readStyle = (name: string) =>
  readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "../styles", name),
    "utf8",
  );

const css = systemCss();
const bottomSheet = readStyle("partials/bottom-sheet.css");
const stageEdit = readStyle("partials/stage-edit.css");
const tokensCss = readStyle("theme/tokens.css");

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
    [0, 1, 2].map(
      (i) => at(a, i) * alpha + at(b, i) * (1 - alpha),
    ) as unknown as Rgb,
  );
}

function block(selector: string, source = css): string {
  const start = source.indexOf(`${selector} {`);
  if (start < 0) {
    throw new Error(`${selector} block not found`);
  }
  return source.slice(start, source.indexOf("\n}", start));
}

function gripBar(): { ink: string; alpha: number } {
  const match = tokensCss.match(
    /--color-sheet-grip:\s*color-mix\(\s*in srgb,\s*var\((--[\w-]+)\)\s*([\d.]+)%,\s*transparent\s*\)/,
  );
  if (match == null) {
    throw new Error("--color-sheet-grip is not a color-mix wash");
  }
  return { ink: at(match, 1), alpha: Number.parseFloat(at(match, 2)) / 100 };
}

function rest(theme: ThemeName, surface = "--color-bg-overlay") {
  const tokens = themeTokens(theme);
  const ground = resolveToken(tokens, surface);
  const { ink, alpha } = gripBar();
  return {
    ground,
    bar: over(resolveToken(tokens, ink), ground, alpha),
    hover: resolveToken(tokens, "--color-text-secondary"),
  };
}

describe("shared sheet and dock grip bar contrast (WCAG 1.4.11, issue 4947)", () => {
  it("sits on the real dock and opaque overlay sheet surfaces", () => {
    expect(block(".sys-sheet")).toMatch(
      /background:\s*var\(--color-bg-overlay\)/,
    );
    expect(block(".edit-dock", stageEdit)).toMatch(
      /background:\s*var\(--color-bg-base\)/,
    );
    expect(block(".bottom-sheet", bottomSheet)).toMatch(
      /background:\s*var\(--color-bg-overlay\)/,
    );
  });

  it("uses one semantic paint for the three grip bars", () => {
    expect(block(".sys-actions-grip::before")).toMatch(
      /background:\s*var\(--color-sheet-grip\)/,
    );
    expect(block(".sys-inspector-grip-bar")).toMatch(
      /background:\s*var\(--color-sheet-grip\)/,
    );
    expect(block(".bottom-sheet-grabber", bottomSheet)).toMatch(
      /background:\s*var\(--color-sheet-grip\)/,
    );
  });

  it.each(THEMES)(
    "keeps the resting bar at 3:1 on the dock and sheet in %s",
    (theme) => {
      for (const surface of ["--color-bg-base", "--color-bg-overlay"]) {
        const { bar, ground } = rest(theme, surface);
        expect(contrastRatio(bar, ground), surface).toBeGreaterThanOrEqual(3);
      }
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
    ).toMatch(/background:\s*var\(--color-sheet-grip-active\)/);
    expect(tokensCss).toContain(
      "--color-sheet-grip-active: var(--color-text-secondary)",
    );
    expect(css).toContain(
      ".sys-inspector-grip:hover .sys-inspector-grip-bar,\n.sys-inspector[data-dragging] .sys-inspector-grip-bar {",
    );
  });

  it("keeps system ink at rest and while the Inspector is active in forced colors", () => {
    const forced = tokensCss.slice(
      tokensCss.indexOf("@media (forced-colors: active)"),
    );
    expect(forced).toContain("--color-sheet-grip: ButtonText");
    expect(forced).toContain("--color-sheet-grip-active: Highlight");
    expect(css).toMatch(
      /\.sys-actions-grip::before,\s*\.sys-inspector-grip-bar\s*{\s*forced-color-adjust: none/,
    );
    expect(bottomSheet).toMatch(
      /\.bottom-sheet-grabber\s*{\s*forced-color-adjust: none/,
    );
    expect(bottomSheet).toMatch(
      /\.bottom-sheet-grabber:has\(\.bottom-sheet-detent:focus-visible\)\s*{\s*outline-color: var\(--color-sheet-grip-active\)/,
    );
  });
});
