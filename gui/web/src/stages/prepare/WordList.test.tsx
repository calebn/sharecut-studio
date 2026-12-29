import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./WordList.stories";

setProjectAnnotations(preview);

const { ManyWords } = composeStories(stories);

it("collapses back to the 5 newest when a search is cleared", async () => {
  render(<ManyWords />);
  await userEvent.type(
    screen.getByRole("searchbox", { name: "Search the word list" }),
    "zor",
  );
  expect(screen.queryAllByRole("listitem")).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
  expect(screen.getAllByRole("listitem")).toHaveLength(5);
});
