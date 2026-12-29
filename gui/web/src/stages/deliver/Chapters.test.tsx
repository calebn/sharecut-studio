import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./Chapters.stories";

setProjectAnnotations(preview);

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

describe("Chapters stories", () => {
  it("list story", async () => {
    const { canvasElement, args } = await show(stories.List);
    const view = within(canvasElement);
    await storyUser.click(
      view.getByRole("button", { name: "Play from The old mill" }),
    );
    expect(args.onPlayFrom).toHaveBeenCalledWith(312.4);
    await storyUser.click(
      view.getByRole("button", { name: "Add at playhead" }),
    );
    expect(view.getAllByRole("listitem")).toHaveLength(5);
    await storyUser.click(
      view.getByRole("button", { name: "Remove Listener mail" }),
    );
    expect(view.getAllByRole("listitem")).toHaveLength(4);
  });

  it("editing story", async () => {
    const { canvasElement } = await show(stories.Editing);
    const view = within(canvasElement);
    const title = view.getByRole("textbox", { name: "Title of Cold open" });
    await storyUser.clear(title);
    await storyUser.type(title, "Welcome");
    expect(title).toHaveValue("Welcome");
    const time = view.getByRole("spinbutton", {
      name: /^Time of The old mill/,
    });
    await storyUser.click(time);
    await storyUser.keyboard("6:00{Enter}");
    expect(
      view.getByRole("spinbutton", { name: /^Time of The old mill/ }),
    ).toHaveAttribute("aria-valuetext", "6:00.0");
  });

  it("empty story", async () => {
    const { canvasElement } = await show(stories.Empty);
    expect(
      within(canvasElement).getByRole("button", { name: "Add at playhead" }),
    ).toBeInTheDocument();
  });

  it("add refused story", async () => {
    const { canvasElement } = await show(stories.AddRefused);
    const view = within(canvasElement);
    await storyUser.click(view.getByRole("button", { name: /^Chapters ?,/ }));
    expect(
      view.getByRole("spinbutton", { name: "Time of After the hour" }),
    ).toHaveAttribute("aria-valuetext", "1:02:05.0");
    await storyUser.click(
      view.getByRole("button", { name: "Add at playhead" }),
    );
    expect(
      await view.findByText("Cold open already starts at 0:00"),
    ).toBeInTheDocument();
    expect(
      view.getByRole("spinbutton", { name: "Time of Cold open" }),
    ).toHaveFocus();
    expect(
      within(view.getByRole("region", { name: "Chapters" })).getAllByRole(
        "listitem",
      ),
    ).toHaveLength(2);
  });
});
