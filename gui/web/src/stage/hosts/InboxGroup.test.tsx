import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./InboxGroup.stories";

describe("InboxGroup stories", () => {
  setProjectAnnotations(preview);
  const composed = composeStories(stories);
  const canvases: HTMLElement[] = [];

  afterEach(() => {
    for (const canvas of canvases.splice(0)) canvas.remove();
  });

  async function show(name: keyof typeof composed) {
    const canvasElement = document.body.appendChild(
      document.createElement("div"),
    );
    canvases.push(canvasElement);
    await composed[name].run({ canvasElement });
    return { canvasElement, canvas: within(canvasElement) };
  }

  it("lists stored recordings of an open room with no button", async () => {
    const { canvas } = await show("Default");
    const group = within(
      canvas.getByRole("region", {
        name: "Recordings in temporary storage",
      }),
    );
    expect(group.queryByRole("button")).toBeNull();
    expect(group.getAllByRole("listitem")).toHaveLength(2);
  });

  it("offers to stop adding recordings from a removed guest", async () => {
    const { canvas } = await show("RemovedPerson");
    expect(canvas.getByText("Noor (removed), Session 3")).toBeVisible();
    expect(
      canvas.getByRole("button", {
        name: "Stop adding recordings from Noor",
      }),
    ).toBeVisible();
  });

  it("focuses Keep adding in the stop question", async () => {
    const { canvas } = await show("RemovedPersonConfirm");
    expect(canvas.getByRole("button", { name: "Keep adding" })).toHaveFocus();
  });

  it("says only that no more audio is accepted once a guest is stopped", async () => {
    const { canvas } = await show("OnlyStopped");
    const group = canvas.getByRole("region", { name: "Removed guests" });
    expect(group).toHaveTextContent(
      "ShareCut won't accept any more audio from Noor in this recording session.",
    );
    expect(group).not.toHaveTextContent("temporary");
    expect(group).not.toHaveTextContent("Last checked");
  });
});
