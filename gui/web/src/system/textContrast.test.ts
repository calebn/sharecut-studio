import { describe, expect, it } from "vitest";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../test/themeTokens";

const THEMES: readonly ThemeName[] = ["dark", "light", "light-auto"];
const GROUNDS = [
  "--color-field",
  "--color-bg-canvas",
  "--color-bg-base",
  "--color-bg-raised",
  "--color-bg-overlay",
  "--color-bg-sunken",
] as const;

/** The studio's axe runs switch color-contrast off (e2e/axe.ts), so the text inks are held here. */
describe("body text contrast (WCAG 1.4.3)", () => {
  it.each(THEMES)(
    "keeps primary and secondary text at 4.5:1 on every ground in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      for (const ink of ["--color-text-primary", "--color-text-secondary"]) {
        for (const ground of GROUNDS) {
          expect(
            contrastRatio(
              resolveToken(tokens, ink),
              resolveToken(tokens, ground),
            ),
            `${theme}: ${ink} on ${ground}`,
          ).toBeGreaterThanOrEqual(4.5);
        }
      }
    },
  );
});
