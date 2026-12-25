import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { expectTip } from "../test/expectTip";
import { VerbButton } from "./VerbButton";

describe("VerbButton", () => {
  it("prints a caption as one hidden word inside the button", () => {
    render(<VerbButton verb="comment" caption="Comment" />);
    const button = screen.getByRole("button", { name: "Comment" });
    const labels = button.querySelectorAll(".sys-dock-label");
    expect(labels).toHaveLength(1);
    expect(labels[0]).toHaveTextContent("Comment");
    expect(labels[0]).toHaveAttribute("aria-hidden", "true");
  });

  it("shows the canonical verb label without changing the shortcut tooltip or accessible name", () => {
    const { rerender } = render(<VerbButton verb="comment" />);
    const button = screen.getByRole("button", { name: "Comment" });
    const title = button.getAttribute("data-tip");
    expect(title).toBeTruthy();
    rerender(<VerbButton verb="comment" showLabel />);
    expect(button).toHaveTextContent("Comment");
    expect(button).toHaveAccessibleName("Comment");
    expectTip(button, title);
  });

  it("without a caption renders no label", () => {
    render(<VerbButton verb="comment" />);
    expect(
      screen
        .getByRole("button", { name: "Comment" })
        .querySelector(".sys-dock-label"),
    ).toBeNull();
  });
});
