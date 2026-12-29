import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { expect, it, vi } from "vitest";
import { RenameProjectPopover } from "./RenameProjectPopover";

it("Enter on an untouched rename card doesn't put the old name back over another window's", async () => {
  const onRename = vi.fn();
  const ref = createRef<HTMLButtonElement>();
  const view = (name: string) => (
    <>
      <button type="button" ref={ref}>
        p
      </button>
      <RenameProjectPopover
        open
        name={name}
        anchorRef={ref}
        onRename={onRename}
        onClose={() => {}}
      />
    </>
  );
  const { rerender } = render(view("Episode 12"));
  rerender(view("Episode 12: Rosa"));
  await userEvent.setup().click(screen.getByRole("button", { name: "Rename" }));
  expect(onRename).not.toHaveBeenCalled();
});
