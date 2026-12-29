import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./TrackMixView.stories";

const { SimilarLongNames, NameAboveControlsAt320, SingleRowWhenWide } =
  composeStories(stories);

let canvas: HTMLElement | undefined;

afterEach(() => canvas?.remove());

async function rowsOf(Story: typeof SimilarLongNames, width: number) {
  await page.viewport(width, 800);
  canvas = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: canvas });
  await document.fonts.ready;
  const rows = [...canvas.querySelectorAll<HTMLElement>(".track-mix-row")];
  expect(rows).toHaveLength(3);
  return rows.map((row) => {
    const name = row.querySelector<HTMLElement>(".track-mix-name")!;
    const mute = row.querySelector<HTMLElement>(".trk-btn")!;
    return {
      row: row.getBoundingClientRect(),
      name,
      nameBox: name.getBoundingClientRect(),
      mute: mute.getBoundingClientRect(),
    };
  });
}

const wraps = (name: HTMLElement) =>
  expect(name.scrollHeight).toBeLessThanOrEqual(name.clientHeight + 1);

describe("TrackMixView layout", () => {
  it("shows similar long names in full above aligned controls", async () => {
    const rows = await rowsOf(SimilarLongNames, 360);
    for (const { row, name, nameBox, mute } of rows) {
      wraps(name);
      expect(nameBox.bottom).toBeLessThanOrEqual(mute.top);
      expect(row.height).toBeGreaterThanOrEqual(56);
    }
    const lefts = rows.map(({ mute }) => mute.left);
    expect(Math.max(...lefts) - Math.min(...lefts)).toBeLessThanOrEqual(1);
  });

  it("keeps names above the controls and volume at least 44 px wide at 320 px", async () => {
    const [long, , short] = await rowsOf(NameAboveControlsAt320, 320);
    for (const { nameBox, mute } of [long!, short!]) {
      expect(nameBox.bottom).toBeLessThanOrEqual(mute.top);
    }
    wraps(long!.name);
    for (const volume of canvas!.querySelectorAll(
      '[role="spinbutton"], input[type="number"]',
    )) {
      expect(volume.getBoundingClientRect().width).toBeGreaterThanOrEqual(44);
    }
  });

  it("puts name and controls on one row when the frame is wide", async () => {
    const rows = await rowsOf(SingleRowWhenWide, 1280);
    const centre = (box: DOMRect) => box.top + box.height / 2;
    for (const { nameBox, mute } of rows) {
      expect(Math.abs(centre(nameBox) - centre(mute))).toBeLessThanOrEqual(4);
    }
  });
});
