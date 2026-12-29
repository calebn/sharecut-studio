import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./Menu.stories";

setProjectAnnotations(preview);

const { More } = composeStories({
  ...stories,
  More: { ...stories.More, play: undefined },
});

it("runs a picked row and closes the menu", async () => {
  const { container } = render(<More />);
  await userEvent.click(screen.getByRole("button", { name: "More" }));
  await More.play?.({ canvasElement: container } as never);
  await userEvent.click(screen.getByRole("menuitem", { name: /Mute/ }));
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
});
