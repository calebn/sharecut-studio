import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./DeliverRail.stories";

describe("DeliverRail stories", () => {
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

  it("lists five outputs and describes the next one", async () => {
    const { canvas } = await show("Rows");
    const nav = within(
      canvas.getByRole("navigation", { name: "Deliver outputs" }),
    );
    expect(nav.getAllByRole("listitem")).toHaveLength(5);
    expect(
      nav.getByRole("button", { name: /^Listen link ?,/ }),
    ).toHaveAccessibleDescription(", suggested next");
  });

  it("keeps only the open row and its verb as tab stops", async () => {
    const { canvas } = await show("Selected");
    const row = canvas.getByRole("button", { name: /^Chapters ?,/ });
    expect(row).toHaveAttribute("aria-current", "true");
    expect(row).toHaveAttribute("tabindex", "0");
    expect(canvas.getByRole("button", { name: "Add chapter" })).toHaveAttribute(
      "tabindex",
      "0",
    );
  });

  it("moves among the rows with End, the arrows and Home, and opens on Enter", async () => {
    const { canvas } = await show("Keyboard");
    const row = (name: RegExp) => canvas.getByRole("button", { name });
    row(/^Episode file ?,/).focus();
    await userEvent.keyboard("{End}");
    expect(row(/^Clips ?,/)).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    const feed = row(/^Show notes and feed ?,/);
    expect(feed).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(feed).toHaveAttribute("aria-current", "true");
    await userEvent.keyboard("{Home}");
    expect(row(/^Episode file ?,/)).toHaveFocus();
  });
});
