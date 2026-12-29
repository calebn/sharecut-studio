import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./StorageSheet.stories";

setProjectAnnotations(preview);

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

const S = composeStories(stories);
const sheet = () => within(screen.getByRole("dialog", { name: "Storage" }));

describe("StorageSheet states", () => {
  it.each([
    ["Loading", "Reading this episode's storage…"],
    ["ReadFailed", "Couldn't read this episode's storage."],
    ["SomeToCopy", /4 of 6 originals copied/],
    ["SomeToCopyPhone", /4 of 6 originals copied/],
    ["AllCopied", /All 6 originals copied/],
    ["Copying", "Copying 2 of 6 · 1.1 GB of 4.1 GB"],
    ["CopyFailed", "1 original couldn't be copied."],
    ["CopyFailedPhone", "1 original couldn't be copied."],
    ["ChangedSinceCopied", "1 original changed since it was copied."],
    [
      "RecordingRoomOpen",
      "Copy after the take stops and guests leave the recording room.",
    ],
    ["NoRecordings", "Nothing to copy yet."],
    ["OnlyInTheBucket", "Get originals back"],
    ["OnlyInTheBucketPhone", "Get originals back"],
    ["DiskTooShort", "Needs 2.9 GB. 1.1 GB free."],
    ["BucketMissingHere", /isn't connected on this computer/],
    [
      "KeyFileNotPrivate",
      /Other users on this computer can read your bucket keys/,
    ],
    [
      "LanBrowser",
      "Connect or change buckets on the computer that runs ShareCut.",
    ],
    ["RemoveRefused", "ep-11"],
    ["FreeingUp", "Freeing 2 of 4 · 1.0 GB of 2.0 GB"],
    [
      "NothingCopiedToFree",
      /Only originals copied to your bucket can be freed/,
    ],
  ] as const)("%s says where things stand", async (name, text) => {
    await show(S[name]);
    expect(sheet().getAllByText(text)[0]).toBeVisible();
  });

  it.each(["NeverConnected", "NeverConnectedPhone"] as const)(
    "%s opens the connect form from the bucket choice",
    async (name) => {
      await show(S[name]);
      expect(
        sheet().getByRole("form", { name: "Connect a bucket" }),
      ).toBeVisible();
    },
  );

  it("warns that an http address isn't encrypted", async () => {
    await show(S.ConnectForm);
    expect(sheet().getByText("This address isn't encrypted.")).toBeVisible();
  });

  it.each(["AskingToFreeUp", "AskingToFreeUpPhone"] as const)(
    "%s focuses Keep them here",
    async (name) => {
      await show(S[name]);
      expect(
        sheet().getByRole("button", { name: "Keep them here" }),
      ).toHaveFocus();
    },
  );
});
