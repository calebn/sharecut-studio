import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as storyModule from "./Timeline.stories";

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("Timeline stack", () => {
  it("names the track and the position slider", async () => {
    const canvas = within(await runStory(composed.ThreeTracks));
    expect(
      canvas.getByRole("group", { name: "Track Maya Okafor" }),
    ).toBeVisible();
    expect(
      canvas.getByRole("slider", { name: "Timeline position" }),
    ).toBeVisible();
  });

  it("gives each of the three lanes a track header", async () => {
    const canvasElement = await runStory(composed.HeadersFitTheirLanes);
    const slots = canvasElement.querySelectorAll(".track-column-row");
    expect(slots).toHaveLength(3);
    for (const slot of slots) {
      expect(slot.querySelector(".sys-track")).not.toBeNull();
    }
  });

  it("lays the volume envelope and its points over a lane", async () => {
    const canvas = within(await runStory(composed.WithEnvelope));
    expect(
      canvas.getByRole("group", { name: "Volume envelope, Maya Okafor" }),
    ).toBeVisible();
    expect(
      canvas.getByRole("slider", { name: "Envelope point 1" }),
    ).toBeVisible();
  });

  it("draws the playheads when zoomed in", async () => {
    const canvasElement = await runStory(composed.DeepZoom);
    expect(
      canvasElement.querySelectorAll(".sys-presence-line").length,
    ).toBeGreaterThan(0);
  });

  it("keeps the position slider on a phone", async () => {
    const canvas = within(await runStory(composed.PhoneFixedPlayhead));
    expect(
      canvas.getByRole("slider", { name: "Timeline position" }),
    ).toBeVisible();
  });

  it("folds nearby people into one flag that lists them", async () => {
    const canvasElement = await runStory(composed.ClusterMenuOpen);
    expect(
      canvasElement.querySelector("button.sys-presence-hit"),
    ).toHaveTextContent("+3");
    const menu = screen.getByRole("menu", { name: "3 people near 0:06" });
    expect(within(menu).getAllByRole("menuitem")).toHaveLength(3);
  });

  it("draws plain marks when a guest cannot go there", async () => {
    const canvasElement = await runStory(composed.GuestCluster);
    expect(canvasElement.querySelectorAll(".sys-presence-flag")).toHaveLength(
      1,
    );
    expect(canvasElement.querySelector(".sys-presence button")).toBeNull();
  });
});
