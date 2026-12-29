import { describe, expect, it } from "vitest";
import { at } from "../test/at";
import { SRC_ROOT, sourceFiles } from "../test/sourceFiles";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../test/themeTokens";

const THEMES: readonly ThemeName[] = ["dark", "light", "light-auto"];
const STATIC_GROUNDS = [
  "--color-field",
  "--color-bg-canvas",
  "--color-bg-base",
  "--color-bg-raised",
  "--color-bg-overlay",
  "--color-bg-sunken",
] as const;
/**
 * Light only: no placeholder host paints these (the Remap row is covered by its
 * own row below), but the light value keeps 4.5:1 there as a margin. Dark does
 * not (neutral-725 chip is 4.4:1), and no input sits on a dark chip or wash.
 */
const LIGHT_MARGIN_GROUNDS = ["--color-chip-selected"] as const;
const grounds = (theme: ThemeName) =>
  theme === "dark"
    ? STATIC_GROUNDS
    : [...STATIC_GROUNDS, ...LIGHT_MARGIN_GROUNDS];
/** The Remap input's group opacity (`.command-palette-remap` in command-palette.css). */
const REMAP_OPACITY = 0.85;

type Rgb = readonly [number, number, number];

function rgb(hex: string): Rgb {
  const n = Number.parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function hex(c: Rgb): string {
  return `#${c.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("")}`;
}

/** `top` at `alpha` over `bottom`, in sRGB like the browser. */
function over(top: string, bottom: string, alpha: number): string {
  const [a, b] = [rgb(top), rgb(bottom)];
  return hex(
    [0, 1, 2].map(
      (i) => at(a, i) * alpha + at(b, i) * (1 - alpha),
    ) as unknown as Rgb,
  );
}

/** The hover wash (`color-mix(ink N%, transparent)`) over a ground. */
function hoverOver(tokens: Map<string, string>, ground: string): string {
  const wash = tokens
    .get("--color-hover")
    ?.replace(/\s+/g, " ")
    .match(
      /color-mix\(\s*in srgb,\s*var\((--[\w-]+)\)\s*([\d.]+)%,\s*transparent\s*\)/,
    );
  if (wash == null) {
    throw new Error("--color-hover is not a color-mix wash");
  }
  return over(
    resolveToken(tokens, at(wash, 1)),
    ground,
    Number.parseFloat(at(wash, 2)) / 100,
  );
}

/**
 * The Remap input's placeholder and field as painted: the whole label is
 * composited at 0.85 over the hover-tinted option row on the palette panel
 * (always the overlay rung).
 */
function remapPaint(tokens: Map<string, string>) {
  const row = hoverOver(tokens, resolveToken(tokens, "--color-bg-overlay"));
  return {
    placeholder: over(
      resolveToken(tokens, "--color-placeholder"),
      row,
      REMAP_OPACITY,
    ),
    field: over(resolveToken(tokens, "--color-field"), row, REMAP_OPACITY),
    typed: over(
      resolveToken(tokens, "--color-text-primary"),
      row,
      REMAP_OPACITY,
    ),
  };
}

describe("placeholder colour contrast (WCAG 1.4.3, issue 5078)", () => {
  it.each(THEMES)(
    "keeps --color-placeholder at 4.5:1 on every static ground in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      const ink = resolveToken(tokens, "--color-placeholder");
      for (const ground of grounds(theme)) {
        expect(
          contrastRatio(ink, resolveToken(tokens, ground)),
          `${theme} on ${ground}`,
        ).toBeGreaterThanOrEqual(4.5);
      }
    },
  );

  it.each(THEMES)(
    "keeps it at 4.5:1 on the hover wash over the field and sunken rungs in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      const ink = resolveToken(tokens, "--color-placeholder");
      for (const ground of ["--color-field", "--color-bg-sunken"]) {
        const painted = hoverOver(tokens, resolveToken(tokens, ground));
        expect(
          contrastRatio(ink, painted),
          `${theme} on hover over ${ground}`,
        ).toBeGreaterThanOrEqual(4.5);
      }
    },
  );

  it.each(THEMES)(
    "keeps the command palette Remap placeholder at 4.5:1 under its 0.85 opacity in %s",
    (theme) => {
      const paint = remapPaint(themeTokens(theme));
      expect(
        contrastRatio(paint.placeholder, paint.field),
      ).toBeGreaterThanOrEqual(4.5);
    },
  );

  it.each(THEMES)(
    "stays at least 2:1 from typed ink, raw and on the Remap row, in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      const placeholder = resolveToken(tokens, "--color-placeholder");
      const typed = resolveToken(tokens, "--color-text-primary");
      expect(contrastRatio(placeholder, typed), "raw").toBeGreaterThanOrEqual(
        2,
      );
      const paint = remapPaint(tokens);
      expect(
        contrastRatio(paint.placeholder, paint.typed),
        "remap",
      ).toBeGreaterThanOrEqual(2);
    },
  );

  it("paints every input and textarea placeholder with the role at full opacity, with no override", () => {
    const rules = [...sourceFiles(SRC_ROOT, /\.css$/)].flatMap(
      ({ rel, text }) =>
        [
          ...text
            .replace(/\/\*[\s\S]*?\*\//g, "")
            .matchAll(
              /([^{}]*::(?:-webkit-input-)?placeholder[^{]*)\{([^}]*)\}/g,
            ),
        ].map((m) => [rel, at(m, 2).replace(/\s+/g, " ").trim()]),
    );
    expect(rules).toEqual([
      [
        "styles/partials/base.css",
        "color: var(--color-placeholder); opacity: 1;",
      ],
    ]);
  });

  it("defines the same placeholder value in both light blocks", () => {
    expect(resolveToken(themeTokens("light-auto"), "--color-placeholder")).toBe(
      resolveToken(themeTokens("light"), "--color-placeholder"),
    );
  });
});
