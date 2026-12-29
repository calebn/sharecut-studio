import { afterEach, describe, expect, it } from "vitest";
import {
  forcedColors,
  mount,
  one,
  rect,
  systemColor,
  unmount,
} from "../test/timelineBrowser";
import { Ruler } from "./Ruler";

afterEach(unmount);

const ruler = (width: number) => (
  <Ruler
    start={604}
    pxPerSecond={20}
    width={width}
    duration={3130}
    playhead={606}
    selection={{ start: 608, end: 614 }}
    onSeek={() => {}}
  />
);

describe("Ruler layout", () => {
  it.each([16, 32])(
    "keeps its labels apart and inside the ruler at 360 px and %s px text",
    async (rootPx) => {
      document.documentElement.style.fontSize = `${rootPx}px`;
      await mount(ruler(360), 360);
      const labels = [
        ...document.querySelectorAll(".sys-ruler-tick-label"),
      ].flatMap((label) =>
        label.textContent ? [label.getBoundingClientRect()] : [],
      );
      expect(labels.length).toBeGreaterThan(1);
      labels.sort((a, b) => a.left - b.left);
      for (let i = 1; i < labels.length; i++) {
        expect(labels[i]!.left).toBeGreaterThanOrEqual(labels[i - 1]!.right);
      }
      expect(labels.at(-1)!.right).toBeLessThanOrEqual(
        rect(".sys-ruler").right + 0.5,
      );
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
    },
  );

  it("draws the playhead, band and grips in Highlight under forced colors", async () => {
    await forcedColors("active");
    try {
      await mount(ruler(640), 640);
      const highlight = systemColor("Highlight");
      for (const part of ["playhead", "selection", "grip"]) {
        expect(
          getComputedStyle(one(`.sys-ruler-${part}`)).backgroundColor,
          part,
        ).toBe(highlight);
      }
      expect(getComputedStyle(one(".sys-ruler")).backgroundColor).not.toBe(
        highlight,
      );
    } finally {
      await forcedColors("none");
    }
  });
});
