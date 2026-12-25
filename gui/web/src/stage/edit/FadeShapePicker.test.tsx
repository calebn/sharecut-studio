import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectTip } from "../../test/expectTip";
import { BUSY_REASON } from "../../ui/disabledReason";
import { UNAVAILABLE_REASON } from "../../utils/disabledReason";
import { FadeShapePicker } from "./FadeShapePicker";

describe("FadeShapePicker", () => {
  it.each(["", "   "])(
    "renders UNAVAILABLE_REASON and wires aria-describedby for blank disabledReason %j",
    async (blank) => {
      const onPick = vi.fn();
      render(
        <FadeShapePicker
          name="Fade in shape"
          curve="s"
          disabledReason={blank}
          onPick={onPick}
        />,
      );
      const note = screen.getByText(UNAVAILABLE_REASON);
      expect(note).toBeVisible();
      const s = screen.getByRole("button", { name: "S" });
      expect(s).toBeDisabled();
      expectTip(s, UNAVAILABLE_REASON);
      expect(s).toHaveAttribute("aria-describedby", note.id);
      await userEvent.click(s);
      expect(onPick).not.toHaveBeenCalled();
    },
  );

  it("uses waitDescription instead of an inline note when BUSY_REASON is active", () => {
    render(
      <FadeShapePicker
        name="Fade in shape"
        curve="linear"
        disabledReason={BUSY_REASON}
        waitDescription="wait-id"
        onPick={vi.fn()}
      />,
    );
    expect(document.querySelector(".fade-shape-reason")).toBeNull();
    expect(screen.getByRole("button", { name: "Linear" })).toHaveAttribute(
      "aria-describedby",
      "wait-id",
    );
  });
});
