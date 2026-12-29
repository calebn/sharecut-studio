import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./RoomAlert.stories";

setProjectAnnotations(preview);
const { PhoneWidth, DarkPhone } = composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  host = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: host });
  return host;
}

describe("RoomAlert at phone width", () => {
  it.each([
    ["light", PhoneWidth],
    ["dark", DarkPhone],
  ])("does not overflow sideways, %s", async (_theme, Story) => {
    const canvas = await show(Story);
    expect(within(canvas).getByRole("status")).toBeInTheDocument();
    const slot = canvas.querySelector<HTMLElement>(".sys-room-alert-slot");
    expect(slot?.clientWidth).toBeGreaterThan(0);
    expect(slot?.scrollWidth).toBeLessThanOrEqual((slot?.clientWidth ?? 0) + 1);
  });
});
