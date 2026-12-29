import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./EditCornerView.stories";

describe("EditCornerView stories", () => {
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

  it("zooms in and toggles the view options", async () => {
    const { canvas } = await show("Default");
    await userEvent.click(canvas.getByRole("button", { name: "Zoom in" }));
    expect(composed.Default.args.onZoomIn).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "View options" }));
    expect(composed.Default.args.onToggleView).toHaveBeenCalledOnce();
  });

  it("marks the eye pressed and expanded while the popover is open", async () => {
    const { canvas } = await show("EyePopoverOpen");
    const eye = canvas.getByRole("button", { name: "View options" });
    expect(eye).toHaveAttribute("aria-pressed", "true");
    expect(eye).toHaveAttribute("aria-expanded", "true");
  });

  it.each(["EyePopoverOpen", "Phone"] as const)(
    "%s offers the scale, amplitude and layers in the popover",
    async (story) => {
      await show(story);
      const dialog = within(
        await screen.findByRole("dialog", { name: "View options" }),
      );
      expect(
        dialog.getByRole("group", { name: "Waveform scale" }),
      ).toBeVisible();
      expect(
        dialog.getByRole("spinbutton", { name: "Waveform amplitude" }),
      ).toBeVisible();
      expect(dialog.getByRole("button", { name: "Prosody" })).toBeVisible();
    },
  );

  it("has no Script toggle on a phone", async () => {
    const { canvas } = await show("Phone");
    expect(
      canvas.queryByRole("button", { name: "Show or hide Script" }),
    ).toBeNull();
  });

  it.each([
    ["FullyZoomedIn", "Zoom in"],
    ["RangeUnavailable", "Select range"],
  ] as const)("%s holds %s", async (story, name) => {
    const { canvas } = await show(story);
    expect(canvas.getByRole("button", { name })).toBeGated();
  });

  it("keeps five buttons at 320 px, with no snap toggle", async () => {
    const { canvas } = await show("Phone320");
    expect(canvas.getAllByRole("button")).toHaveLength(5);
    expect(
      canvas.queryByRole("button", { name: "Snap to cut points" }),
    ).toBeNull();
  });

  it("toggles the range mode and shows when it is armed", async () => {
    const touch = await show("TouchWithRange");
    const toggle = touch.canvas.getByRole("button", { name: "Select range" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    expect(composed.TouchWithRange.args.range?.onToggle).toHaveBeenCalledOnce();
    const armed = await show("RangeArmed");
    expect(
      armed.canvas.getByRole("button", { name: "Select range" }),
    ).toHaveAttribute("aria-pressed", "true");
  });
});
