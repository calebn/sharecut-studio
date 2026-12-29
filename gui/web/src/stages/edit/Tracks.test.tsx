import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./Tracks.stories";

setProjectAnnotations(preview);

const { ThreeTracks, Soloed, MutedAndRebuilding, Phone, ReadOnlyGuest } =
  composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("Tracks stories", () => {
  it("selects a clip as the one tab stop and keeps handles out of the order", async () => {
    const canvasElement = await runStory(ThreeTracks);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Maya, take 2" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      canvas.getAllByRole("slider").filter((handle) => handle.tabIndex === 0),
    ).toHaveLength(0);
    expect(
      canvas.getByRole("button", { name: "Maya, take 2" }),
    ).toHaveAttribute("tabindex", "0");
    expect(canvas.getByRole("button", { name: "Maya, intro" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("silences the others by solo without pressing Mute", async () => {
    const canvasElement = await runStory(Soloed);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Mute Maya Okafor" }),
    ).toHaveAccessibleDescription(
      /^Mute\. Not muted: silent because you soloed/,
    );
    expect(
      canvas.getByRole("button", { name: "Mute Anneke de Vries" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("marks the muted track and the rebuilding one", async () => {
    const canvasElement = await runStory(MutedAndRebuilding);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Mute Music bed" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      canvas.getByRole("button", { name: "Anneke de Vries" }),
    ).toHaveAccessibleDescription("Rebuilding");
  });

  it("has no volume fields on a phone", async () => {
    const canvasElement = await runStory(Phone);
    const canvas = within(canvasElement);
    expect(canvas.queryByRole("spinbutton")).toBeNull();
    expect(
      canvas.getByRole("button", { name: "Anneke de Vries" }),
    ).toBeVisible();
  });

  it("gives a guest no sliders and a disabled Mute", async () => {
    const canvasElement = await runStory(ReadOnlyGuest);
    const canvas = within(canvasElement);
    expect(canvas.queryByRole("slider")).toBeNull();
    expect(
      canvas.getByRole("button", { name: "Mute Music bed" }),
    ).toHaveAttribute("aria-disabled", "true");
  });
});
