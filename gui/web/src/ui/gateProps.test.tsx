import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { Button } from "./Button";
import { gateProps, selfWait } from "./disabledReason";

describe("gateProps", () => {
  const onClick = vi.fn();
  const props = { onClick, "aria-describedby": "note" };

  it.each([null, undefined])("leaves the props alone for %s", (reason) => {
    expect(gateProps(reason, props)).toEqual({
      ...props,
      onKeyDown: expect.any(Function),
    });
  });

  it.each([
    ["a self-wait", selfWait("Saving."), "Saving."],
    ["a blank self-wait", selfWait(""), UNAVAILABLE_REASON],
  ])("disables %s with its text as the tip", (_name, reason, text) => {
    expect(gateProps(reason, props)).toEqual({
      ...props,
      disabled: true,
      "data-tip": text,
    });
  });

  it.each([
    ["a gate", "Add a name.", "Add a name."],
    ["a blank gate", " ", UNAVAILABLE_REASON],
  ])("gates %s: aria-disabled and its own click", (_name, reason, text) => {
    const gated = gateProps(reason, {
      ...props,
      onClickCapture: onClick,
      onDoubleClick: onClick,
      onMouseDown: onClick,
      onPointerDown: onClick,
      onPointerUp: onClick,
      onKeyDown: onClick,
    });
    expect(gated).toEqual({
      "aria-describedby": "note",
      "aria-disabled": true,
      "data-tip": text,
      onClick: expect.not.toBeOneOf([onClick]),
      onMouseDown: expect.not.toBeOneOf([onClick]),
      onPointerUp: onClick,
      onKeyDown: onClick,
    });
  });
});

it("a button in its own wait is natively disabled and Tab skips it", async () => {
  render(
    <>
      <Button disabledReason={selfWait("Saving.")}>Save</Button>
      <Button>Next</Button>
    </>,
  );
  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toHaveAttribute("disabled");
  expect(save).toHaveAttribute("data-tip", "Saving.");
  expect(save).toHaveAccessibleDescription("Saving.");
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Next" })).toHaveFocus();
});
