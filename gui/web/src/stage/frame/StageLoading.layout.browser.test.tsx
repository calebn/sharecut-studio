import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { StageLoading } from "./StageLoading";

afterEach(cleanup);

const rect = (selector: string) => {
  const found = document.querySelector(selector);
  if (!found) throw new Error(`no ${selector}`);
  return found.getBoundingClientRect();
};

describe("the Edit loading skeleton", () => {
  for (const [shell, width, height] of [
    ["phone", 360, 800],
    ["desktop", 1280, 900],
  ] as const) {
    it(`fits the ${shell} frame without sideways scroll at ${width}px`, async () => {
      await page.viewport(width, height);
      render(
        <StageLoading
          stage="edit"
          shell={shell}
          elapsedMs={500}
          onRetry={() => {}}
        />,
      );
      await document.fonts.ready;

      const ruler = rect(".stage-loading-block--ruler");
      expect(ruler.width).toBeGreaterThan(0);
      const script = document.querySelector(".stage-loading-block--side");
      if (shell === "phone") {
        expect(script?.getClientRects().length).toBe(0);
      } else {
        expect(rect(".stage-loading-block--side").left).toBeGreaterThanOrEqual(
          ruler.right,
        );
      }
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
    });
  }
});
