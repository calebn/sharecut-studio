import { cleanup, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { userEvent } from "vitest/browser";
import { releasePointerFocus } from "./focusTarget";
import { Menu, MenuItem } from "./Menu";

function Harness({ reason }: { reason?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label="People"
      trigger={(props) => (
        <button type="button" {...props}>
          More
        </button>
      )}
    >
      <MenuItem disabledReason={reason}>Follow Ada</MenuItem>
    </Menu>
  );
}

const nextFrame = () =>
  new Promise((done) => requestAnimationFrame(() => done(undefined)));

describe("a menu row that gates while a mouse-opened menu has it focused", () => {
  let stop: (() => void) | undefined;
  afterEach(() => {
    stop?.();
    cleanup();
  });

  it("keeps the menu open with the row focused", async () => {
    stop = releasePointerFocus();
    const view = render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const row = screen.getByRole("menuitem");
    await expect.poll(() => document.activeElement).toBe(row);
    expect(row.matches(":focus-visible")).toBe(false);

    view.rerender(<Harness reason="They left." />);
    await nextFrame();
    await nextFrame();

    expect(screen.queryByRole("menu")).not.toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("menuitem"));
  });
});
