import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { StatusPill } from "./StatusPill";

it("shows its words and names its state", () => {
  render(<StatusPill state="done" text="Edited" />);
  expect(screen.getByText("Edited")).toBeInTheDocument();
  expect(screen.getByText("Done")).toBeInTheDocument();
});
