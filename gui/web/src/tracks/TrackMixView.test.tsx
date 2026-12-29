import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./TrackMixView.stories";

setProjectAnnotations(preview);

const {
  Phone360,
  ReadOnly,
  SavedAndImplied,
  LongNames,
  ManyTracks,
  Empty,
  Loading,
} = composeStories({
  ...stories,
  Phone360: { ...stories.Phone360, play: undefined },
  ReadOnly: { ...stories.ReadOnly, play: undefined },
});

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

describe("TrackMixView stories", () => {
  it("mutes and solos from the list, implying mute on the others", async () => {
    const canvasElement = await runStory(Phone360);
    const canvas = within(canvasElement);
    expect(canvas.getAllByRole("listitem")).toHaveLength(6);
    await userEvent.click(canvas.getByRole("button", { name: "Mute Avery" }));
    expect(canvas.getByRole("button", { name: "Mute Avery" })).toHaveAttribute(
      "data-mute-state",
      "saved",
    );
    expect(Phone360.args.onMute).toHaveBeenCalledWith("track-1");
    await userEvent.click(
      canvas.getByRole("button", { name: "Solo Mira voice" }),
    );
    expect(
      canvas.getByRole("button", { name: "Solo Mira voice" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(canvas.getByRole("button", { name: "Mute Quinn" })).toHaveAttribute(
      "data-mute-state",
      "implied",
    );
  });

  it("keeps volume and saved mute read-only while listen mute still works", async () => {
    const canvasElement = await runStory(ReadOnly);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("spinbutton", { name: "Volume Mira voice" }),
    ).toHaveAttribute("aria-readonly", "true");
    expect(
      canvas.getByText(/Only the host and editors can change volume/),
    ).toBeVisible();
    expect(canvas.getByRole("button", { name: "Mute Avery" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await userEvent.click(
      canvas.getByRole("button", { name: "Mute Mira voice" }),
    );
    expect(
      canvas.getByRole("button", { name: "Mute Mira voice" }),
    ).toHaveAttribute("data-mute-state", "listen");
    expect(canvas.getByText(/Shared playback uses Full mix/)).toBeVisible();
  });

  it("tells saved mute from implied mute", async () => {
    const canvasElement = await runStory(SavedAndImplied);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Mute Avery" })).toHaveAttribute(
      "data-mute-state",
      "saved",
    );
    expect(canvas.getByRole("button", { name: "Mute Quinn" })).toHaveAttribute(
      "data-mute-state",
      "implied",
    );
  });

  it("names the volume field with the whole track name", async () => {
    const canvasElement = await runStory(LongNames);
    expect(
      within(canvasElement).getByRole("spinbutton", {
        name: "Volume Mira voice with a very long descriptive recording name",
      }),
    ).toHaveAttribute("aria-valuenow", "-3");
  });

  it("lists all eighteen tracks", async () => {
    const canvasElement = await runStory(ManyTracks);
    expect(within(canvasElement).getAllByRole("listitem")).toHaveLength(18);
  });

  it("says how to add tracks", async () => {
    const canvasElement = await runStory(Empty);
    expect(
      within(canvasElement).getByText(
        "No tracks yet. Add or import audio from More.",
      ),
    ).toBeVisible();
  });

  it("marks the list busy while loading", async () => {
    const canvasElement = await runStory(Loading);
    expect(
      within(canvasElement).getByLabelText("Loading tracks"),
    ).toHaveAttribute("aria-busy", "true");
  });
});
