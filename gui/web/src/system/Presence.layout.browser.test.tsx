import { composeStories } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import {
  forcedColors,
  hitAt,
  mount,
  one,
  rect,
  unmount,
} from "../test/timelineBrowser";
import { Lane } from "./Lane";
import { Presence } from "./Presence";
import * as stories from "./Presence.stories";
import { presenceFlags } from "./presenceMath";

afterEach(unmount);

async function render() {
  const view = { start: 0, pxPerSecond: 24, width: 360 };
  const flags = presenceFlags(
    [
      { id: "maya", name: "Maya Okafor", colorIndex: 0, playhead: 8 },
      { id: "edge", name: "Edgar Stone", colorIndex: 4, playhead: 14.8 },
    ],
    { ...view, hit: 24, rem: 32 },
  );
  await mount(
    <div style={{ position: "relative", inlineSize: 360 }}>
      <Lane name="Maya" colorIndex={0} {...view} />
      <Presence
        {...view}
        flags={flags}
        rows={[{ id: "maya", top: 0, height: 72 }]}
        selections={[
          {
            id: "sel",
            personId: "maya",
            laneId: "maya",
            start: 2,
            end: 6,
            colorIndex: 0,
          },
        ]}
        hit={24}
      />
    </div>,
    360,
  );
}

it("keeps a flag at the right edge inside the column at 200% text, and its line takes no pointer", async () => {
  document.documentElement.style.fontSize = "32px";
  await render();
  const flag = rect('.sys-presence-flag[data-person="edge"]');
  expect(flag.right).toBeLessThanOrEqual(360);
  const line = rect(
    '.sys-presence-person[data-person="maya"] .sys-presence-line',
  );
  expect(
    hitAt(line.left + 0.5, line.top + 60)?.closest(".sys-presence"),
  ).toBeNull();
});

it("keeps the lane edge, the line and a dashed selection as borders under forced colors", async () => {
  await forcedColors("active");
  try {
    await render();
    const edge = getComputedStyle(one(".sys-lane"), "::before");
    const line = getComputedStyle(one(".sys-presence-line"));
    const outline = getComputedStyle(one(".sys-presence-sel"));
    for (const [width, color] of [
      [edge.borderInlineStartWidth, edge.borderInlineStartColor],
      [line.borderInlineStartWidth, line.borderInlineStartColor],
      [outline.borderTopWidth, outline.borderTopColor],
    ]) {
      expect(Number.parseFloat(width!)).toBeGreaterThan(0);
      expect(color).not.toBe("rgba(0, 0, 0, 0)");
    }
    expect(outline.borderTopStyle).toBe("dashed");
  } finally {
    await forcedColors("none");
  }
});

const S = composeStories(stories);

it("keeps the flags on the top edge of a vertical scroll while the lines move", async () => {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  try {
    await S.FlagPinnedUnderScroll.run({ canvasElement });
    const scroller = screen.getByTestId("presence-scroller");
    await expect.poll(() => scroller.scrollTop).toBe(40);
    const flag = one(".sys-presence-hit").getBoundingClientRect();
    const line = one(".sys-presence-line").getBoundingClientRect();
    const top = scroller.getBoundingClientRect().top;
    expect(Math.abs(flag.top - top)).toBeLessThan(1);
    scroller.scrollTop = 0;
    await expect
      .poll(
        () => one(".sys-presence-line").getBoundingClientRect().top - line.top,
      )
      .toBeGreaterThan(39);
  } finally {
    canvasElement.remove();
  }
});
