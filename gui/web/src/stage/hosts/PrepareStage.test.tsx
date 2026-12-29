import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import { useDawStore } from "../../state/dawStore";
import * as stories from "./PrepareStage.stories";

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

const S = composeStories({
  ...stories,
  GuestEditor: { ...stories.GuestEditor, play: undefined },
  LoadError: { ...stories.LoadError, play: undefined },
});

// The mounted stage still has React work queued; let it run before jsdom goes.
afterAll(() => new Promise((done) => setTimeout(done, 100)));
const ready = () => screen.findByRole("heading", { name: /Getting ready/ });
const importAudio = () => screen.findByRole("button", { name: /Import audio/ });
const host = (canvas: HTMLElement) =>
  canvas.querySelector<HTMLElement>("[data-stage-host='prepare']");

describe("Prepare stage host", () => {
  it("shows Getting ready with Import audio and Record", async () => {
    await show(S.Default);
    expect(await ready()).toBeVisible();
    expect(await importAudio()).toBeVisible();
    expect(screen.getByRole("button", { name: /^Record/ })).toBeVisible();
  });

  it("holds the hand-off while the pipeline runs", async () => {
    await show(S.Running);
    expect(
      await screen.findByRole("button", { name: /^(Review|Edit)\b/ }),
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("has no Getting ready without tracks", async () => {
    await show(S.Empty);
    expect(await importAudio()).toBeVisible();
    expect(screen.queryByRole("heading", { name: /Getting ready/ })).toBeNull();
  });

  it("is busy while the project loads", async () => {
    const canvas = await show(S.Loading);
    await screen.findByRole("main", { name: "Prepare" });
    expect(host(canvas)).toHaveAttribute("aria-busy", "true");
  });

  it("retries a failed load", async () => {
    const canvas = await show(S.LoadError);
    await userEvent.click(
      await within(host(canvas) as HTMLElement).findByRole("button", {
        name: "Try again",
      }),
    );
    expect(S.LoadError.args.loadFailure?.onRetry).toHaveBeenCalledOnce();
  });

  it("draws the phone form, with and without tracks", async () => {
    await show(S.Phone);
    expect(await ready()).toBeVisible();
    await show(S.PhoneEmpty);
    expect(await importAudio()).toBeVisible();
  });

  it("refuses a guest editor and sends them to Edit", async () => {
    await show(S.GuestEditor);
    expect(await screen.findByText("This link can't open that")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Import audio/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^Go to Edit/ }));
    await waitFor(() => expect(useDawStore.getState().stage).toBe("edit"));
  });
});
