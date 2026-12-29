import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { StageBar } from "./StageBar";
import "../styles/daw.css";

afterEach(cleanup);

const rect = (el: Element) => el.getBoundingClientRect();

describe("the phone tab bar with a Record pill", () => {
  it.each([
    [320, "live", 3_723_000],
    [360, "live", 724_000],
    [390, "paused", 724_000],
  ] as const)(
    "fits five touch targets at %i px (%s, %i ms)",
    async (width, kind, clockMs) => {
      await page.viewport(width, 800);
      const view = render(
        <StageBar
          form="tabs"
          active="review"
          onSelect={() => {}}
          record={
            kind === "live" ? { kind, clockMs, receivedAtMs: null } : { kind }
          }
        />,
      );
      await document.fonts.ready;
      const list = view.getByRole("tablist", { name: "Stages" });
      const tabs = view.getAllByRole("tab");
      const record = tabs[0]!;
      const pill = record.querySelector(".sys-stage-badge--pill");
      const icon = record.querySelector("svg");
      if (!pill || !icon) throw new Error("Record tab has no pill or icon");
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
      for (const tab of tabs) {
        const box = rect(tab);
        expect(box.width).toBeGreaterThanOrEqual(44);
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.left).toBeGreaterThanOrEqual(rect(list).left);
        expect(box.right).toBeLessThanOrEqual(rect(list).right + 0.5);
      }
      expect(rect(pill).left).toBeGreaterThanOrEqual(rect(record).left);
      expect(rect(pill).right).toBeLessThanOrEqual(rect(record).right);
      expect(rect(pill).top).toBeGreaterThanOrEqual(rect(icon).bottom - 1);
    },
  );
});
