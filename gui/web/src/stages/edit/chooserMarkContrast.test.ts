import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  contrastRatio,
  resolveToken,
  type ThemeName,
  themeTokens,
} from "../../test/themeTokens";

const css = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../../styles/partials/stage-edit-chooser-mark.css",
  ),
  "utf8",
);

function declared(property: string): string {
  const rule = /\.edit-target-chooser-mark \{([^}]*)\}/.exec(css);
  const value = new RegExp(`${property}: var\\((--[\\w-]+)\\)`).exec(
    rule?.[1] ?? "",
  );
  return value?.[1] ?? "";
}

describe("Chooser selected mark", () => {
  it.each<ThemeName>(["light", "dark"])(
    "reaches 3:1 against the chip and the check reads on the badge in %s",
    (theme) => {
      const tokens = themeTokens(theme);
      const badge = resolveToken(tokens, declared("background"));
      expect(
        contrastRatio(badge, resolveToken(tokens, "--color-bg-overlay")),
      ).toBeGreaterThanOrEqual(3);
      expect(
        contrastRatio(badge, resolveToken(tokens, declared("color"))),
      ).toBeGreaterThanOrEqual(3);
    },
  );
});
