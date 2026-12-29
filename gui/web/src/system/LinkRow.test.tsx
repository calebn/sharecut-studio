import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as linkRowStories from "./LinkRow.stories";

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const stories = composeStories(linkRowStories);

describe("LinkRow stories", () => {
  it("says a fresh link is made on copy, and copies", async () => {
    const { canvas } = await show(stories.Fresh);
    expect(canvas.getByText("Made when you copy it")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Copy" }));
    expect(stories.Fresh.args.onCopy).toHaveBeenCalledOnce();
  });

  it("names who opened it", async () => {
    const { canvas } = await show(stories.WithViewers);
    expect(
      canvas.getByRole("img", { name: "Opened by Rosa, Jon" }),
    ).toBeInTheDocument();
  });

  it("counts openers past those drawn", async () => {
    const { canvas } = await show(stories.People);
    expect(canvas.getByTestId("link-opened-count")).toHaveTextContent("7");
  });

  it("says to select and copy when the phone clipboard is refused", async () => {
    const { canvas } = await show(stories.PhoneBlocked);
    expect(
      canvas.getByRole("button", { name: "Select the link, then copy" }),
    ).toBeInTheDocument();
  });

  it("offers Share on a phone", async () => {
    const { canvas } = await show(stories.Phone);
    expect(canvas.getByRole("button", { name: "Share" })).toBeInTheDocument();
  });

  it("reports the chosen role", async () => {
    const { canvas } = await show(stories.RoleChoice);
    await userEvent.click(
      canvas.getByRole("button", { name: "Editor: can edit" }),
    );
    expect(stories.RoleChoice.args.onRole).toHaveBeenCalledWith("editor");
  });

  it("shows a pinned link as pressed", async () => {
    const { canvas } = await show(stories.Pinned);
    expect(
      canvas.getByRole("button", { name: "Pin to this version" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("asks to pin", async () => {
    const { canvas } = await show(stories.PinToggle);
    await userEvent.click(
      canvas.getByRole("button", { name: "Pin to this version" }),
    );
    expect(stories.PinToggle.args.pin?.onChange).toHaveBeenCalledWith(true);
  });

  it("opens More with Stop sharing", async () => {
    await show(stories.More);
    const menu = await screen.findByRole("menu");
    await waitFor(() => expect(menu).toBeVisible());
    expect(
      within(menu).getByRole("menuitem", { name: "Stop sharing" }),
    ).toBeVisible();
  });

  it.each([
    ["OnlineAnywhere", /from anywhere/],
    ["NetworkOnly", /Only people on this network can open it/],
  ] as const)("explains the reach glyph in %s", async (name, text) => {
    const { canvas } = await show(stories[name]);
    await waitFor(() => expect(canvas.getByText(text)).toBeVisible());
  });
});
