import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as recordStories from "./RecordStage.stories";

const { NoRoomWithTarget, TargetGone } = composeStories(recordStories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
  document.documentElement.style.fontSize = "";
});

async function mount(
  story: typeof NoRoomWithTarget,
  width: number,
  fontPercent: number,
) {
  await page.viewport(width, 800);
  document.documentElement.style.fontSize = `${fontPercent}%`;
  host = document.createElement("div");
  host.id = "storybook-root";
  document.body.appendChild(host);
  await story.run({ canvasElement: host, globals: { theme: "light" } });
  await document.fonts.ready;
  const note = host.querySelector<HTMLElement>(".stage-host-record-target");
  const card = host.querySelector<HTMLElement>(
    ".stage-host-record-empty:not(.stage-host-record-target)",
  );
  if (!note || !card) throw new Error("missing target note or card");
  return { note, card };
}

describe("the Record target note", () => {
  for (const [width, percent] of [
    [320, 100],
    [320, 200],
    [1024, 100],
  ] as const) {
    it(`shares the card's inset and fits at ${width}px, ${percent}% text`, async () => {
      for (const story of [NoRoomWithTarget, TargetGone]) {
        const { note, card } = await mount(story, width, percent);
        const noteBox = note.getBoundingClientRect();
        expect(noteBox.left).toBeGreaterThan(0);
        expect(noteBox.left).toBeCloseTo(card.getBoundingClientRect().left, 0);
        expect(noteBox.right).toBeLessThanOrEqual(width);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
        host?.remove();
        host = undefined;
      }
    });
  }
});
