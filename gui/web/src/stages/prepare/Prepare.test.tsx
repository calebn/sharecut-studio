import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { waitFor, within } from "@testing-library/react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import { fileDataTransfer, fireDrag } from "../../storybook/storyPlay";
import * as stories from "./Prepare.stories";

setProjectAnnotations(preview);

const stageStatus = (root: HTMLElement) =>
  root.querySelector(".sys-prepare > p[role='status']") as HTMLElement;

async function openReady(canvasElement: HTMLElement) {
  const summary = canvasElement.querySelector<HTMLButtonElement>(
    ".sys-prepare-summary",
  );
  if (
    summary &&
    getComputedStyle(summary).display !== "none" &&
    summary.getAttribute("aria-expanded") === "false"
  ) {
    await storyUser.click(summary);
  }
}

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("Prepare stories", () => {
  it("empty story", async () => {
    const { args, canvasElement } = await show(stories.Empty);
    const canvas = within(canvasElement);
    expect(canvas.getAllByRole("heading", { level: 2 })).toHaveLength(1);
    await storyUser.click(
      canvas.getByRole("button", { name: /^Import audio/ }),
    );
    expect(args.onImport).toHaveBeenCalled();
    expect(stageStatus(canvasElement)).toHaveTextContent("");
  });

  it("drop hover story", async () => {
    const { canvasElement } = await show(stories.DropHover);
    expect(stageStatus(canvasElement)).toHaveTextContent(
      "Drop to add 3 files.",
    );
  });

  it("drop on card story", async () => {
    const { canvasElement } = await show(stories.DropOnCard);
    const canvas = within(canvasElement);
    const card = canvas.getByRole("region", { name: "Voice 1, Maya" });
    const label = () => canvasElement.querySelector(".sys-drop-label");
    expect(label()).toHaveTextContent("Drop to add 1 file");
    const dataTransfer = fileDataTransfer([
      new File(["RIFF"], "take2.wav", { type: "audio/wav" }),
    ]);
    fireDrag(card, "dragenter", dataTransfer);
    await waitFor(() =>
      expect(label()).toHaveTextContent("Replace Maya's audio"),
    );
    fireDrag(card, "dragleave", dataTransfer);
    await waitFor(() =>
      expect(label()).toHaveTextContent("Drop to add 1 file"),
    );
  });

  it("importing story", async () => {
    const { canvasElement } = await show(stories.Importing);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent("Adding 3 files.");
    expect(canvas.getByText("Uploading")).toBeVisible();
  });

  it("transcribing story", async () => {
    const { canvasElement } = await show(stories.Transcribing);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent("Processing started.");
    await openReady(canvasElement);
    const bar = canvas.getAllByRole("progressbar", { name: "Transcribe" })[0];
    expect(bar).toHaveAttribute(
      "aria-valuetext",
      "2 of 3 speakers · about 1 min left",
    );
  });

  it("needs speaker names story", async () => {
    const { canvasElement } = await show(stories.NeedsSpeakerNames);
    const canvas = within(canvasElement);
    const names = canvas.getAllByLabelText(/^Speaker name/);
    const firstName = names[0];
    if (!firstName) throw new Error("Expected speaker name input");
    await storyUser.type(firstName, "Maya");
    expect(canvas.getByRole("button", { name: "Hear Maya" })).toBeVisible();
    expect(stageStatus(canvasElement)).toHaveTextContent("Processing started.");
  });

  it("needs model story", async () => {
    const { canvasElement } = await show(stories.NeedsModel);
    const canvas = within(canvasElement);
    await openReady(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Get the transcription model" }),
    ).toBeVisible();
  });

  it("done story", async () => {
    const { args, canvasElement } = await show(stories.Done);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent(
      "Done. Review 14 suggestions.",
    );
    expect(
      canvas.getByRole("heading", { level: 3, name: "Word list" }),
    ).toBeVisible();
    expect(
      canvas.getAllByRole("button", { name: /Review 14 suggestions/ }),
    ).toHaveLength(1);
    await storyUser.click(
      canvas.getByRole("button", { name: /Review 14 suggestions/ }),
    );
    expect(args.onHandoff).toHaveBeenCalled();
  });

  it("new audio waiting story", async () => {
    const { args, canvasElement } = await show(stories.NewAudioWaiting);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent(
      "New audio is waiting. Process new audio when you are ready.",
    );
    await openReady(canvasElement);
    expect(canvas.getByText("New audio waiting")).toBeVisible();
    expect(
      canvas.getByText("14:11 of audio · not processed yet"),
    ).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: "Skip, Clean and level" }),
    );
    expect(args.onRowAction).toHaveBeenCalledWith("clean", "skip");
    await storyUser.click(
      canvas.getByRole("button", { name: /Process new audio/ }),
    );
    expect(args.onHandoff).toHaveBeenCalled();
  });

  it("new audio row skipped story", async () => {
    const { args, canvasElement } = await show(stories.NewAudioRowSkipped);
    const canvas = within(canvasElement);
    await openReady(canvasElement);
    expect(canvas.getByText(/^Skipped this time/)).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: "Include, Line up tracks" }),
    );
    expect(args.onRowAction).toHaveBeenCalledWith("align", "include");
  });

  it("after run reused story", async () => {
    const { canvasElement } = await show(stories.AfterRunReused);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent(
      "Done. Review 16 suggestions.",
    );
    await openReady(canvasElement);
    expect(
      canvas.getByText("Done in 1 min 12 s. Reused 3 of 4 transcripts."),
    ).toBeVisible();
    expect(canvas.getByText("1 new · 3 reused")).toBeVisible();
    expect(canvas.queryByText("New")).toBeNull();
    expect(canvas.queryByText("New audio waiting")).toBeNull();
  });

  it("step failed story", async () => {
    const { args, canvasElement } = await show(stories.StepFailed);
    const canvas = within(canvasElement);
    expect(stageStatus(canvasElement)).toHaveTextContent(
      "Transcribing failed. Try again. The computer ran out of memory.",
    );
    await openReady(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: /^Try again/ }));
    expect(args.onRowAction).toHaveBeenCalledWith("transcribe", "try-again");
  });

  it("two sessions story", async () => {
    const { canvasElement } = await show(stories.TwoSessions);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("region", { name: "Voice 1, Maya" })).toBeVisible();
    expect(canvas.getByRole("region", { name: "Voice 3, Maya" })).toBeVisible();
  });

  it("phone not started story", async () => {
    const { canvasElement } = await show(stories.PhoneNotStarted);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Prepare audio, Transcribe" }),
    ).toBeVisible();
  });
});
