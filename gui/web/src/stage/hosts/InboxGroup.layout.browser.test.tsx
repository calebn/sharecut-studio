import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as recordStories from "./RecordStage.stories";

const { StoredUnderOpenRoom } = composeStories(recordStories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
  document.documentElement.style.fontSize = "";
});

describe("stored recordings under an open room", () => {
  for (const [width, percent] of [
    [320, 100],
    [320, 200],
    [1280, 100],
  ] as const) {
    it(`leave the live room its full height at ${width}px, ${percent}% text`, async () => {
      await page.viewport(width, 800);
      document.documentElement.style.fontSize = `${percent}%`;
      host = document.createElement("div");
      host.id = "storybook-root";
      host.style.blockSize = "800px";
      host.style.display = "flex";
      host.style.flexDirection = "column";
      document.body.appendChild(host);
      await StoredUnderOpenRoom.run({
        canvasElement: host,
        globals: { theme: "light" },
      });
      await document.fonts.ready;

      const scroller = host.querySelector<HTMLElement>(".stage-host--record");
      const live = host.querySelector<HTMLElement>(".stage-host-record-live");
      const group = host.querySelector<HTMLElement>(".stage-host-record-empty");
      if (!scroller || !live || !group) throw new Error("missing stage parts");
      expect(live.getBoundingClientRect().height).toBeGreaterThanOrEqual(
        scroller.clientHeight - 1,
      );
      expect(group.getBoundingClientRect().top).toBeGreaterThanOrEqual(
        live.getBoundingClientRect().bottom - 1,
      );
      expect(group.scrollWidth).toBeLessThanOrEqual(group.clientWidth);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
    });
  }
});
