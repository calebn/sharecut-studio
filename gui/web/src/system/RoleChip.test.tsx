import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { RoleChip } from "./RoleChip";

it("names what the link lets someone do", () => {
  render(<RoleChip access="viewer" />);
  expect(
    screen.getByRole("img", { name: "Viewer: can listen" }),
  ).toBeInTheDocument();
});

it("keeps the role as its name and drops the word when compact", () => {
  render(<RoleChip access="commenter" compact />);
  expect(
    screen.getByRole("img", { name: "Commenter: can comment" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("Commenter")).toBeNull();
});
