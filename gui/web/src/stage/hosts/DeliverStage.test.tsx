import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import { useDawStore } from "../../state/dawStore";
import * as stories from "./DeliverStage.stories";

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
  LoadError: { ...stories.LoadError, play: undefined },
});

// The mounted stage still has React work queued; let it run before jsdom goes.
afterAll(() => new Promise((done) => setTimeout(done, 100)));
const exportButton = () => screen.findByRole("button", { name: "Export" });
const host = (canvas: HTMLElement) =>
  canvas.querySelector<HTMLElement>("[data-stage-host='deliver']");

describe("Deliver stage host", () => {
  it.each(["Ready", "Empty", "Phone"] as const)(
    "offers Export (%s)",
    async (name) => {
      await show(S[name]);
      expect(await exportButton()).toBeVisible();
    },
  );

  it("lists the project's formats, with WAV gated", async () => {
    await show(S.ExportFormats);
    const formats = await screen.findByRole("group", { name: "Formats" });
    await waitFor(() =>
      expect(within(formats).getByRole("button", { name: "WAV" })).toBeGated(),
    );
    expect(
      within(formats).getByRole("button", { name: /^MP3/ }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/written with every export/)).toBeVisible();
  });

  it("goes to Review from a readiness fix", async () => {
    await show(S.ItemsOpen);
    await waitFor(() => expect(useDawStore.getState().stage).toBe("review"));
  });

  it("is busy while the project loads", async () => {
    const canvas = await show(S.Loading);
    await screen.findByRole("main", { name: "Deliver" });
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

  it("refuses a guest link and offers Review", async () => {
    await show(S.GuestCommenter);
    expect(await screen.findByText("This link can't open that")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /^(Copy|Share) listen link$/ }),
    ).toBeNull();
    expect(screen.getByRole("button", { name: "Go to Review" })).toBeVisible();
  });
});
