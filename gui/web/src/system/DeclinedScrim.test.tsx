import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectTip } from "../test/expectTip";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { DeclinedScrim } from "./DeclinedScrim";
import * as joinSheetModel from "./joinSheetModel";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("DeclinedScrim", () => {
  it("gives a guest whose browser can't record the step and no Join to press", () => {
    const blocked = {
      text: "Use another browser.",
      unavailable: true,
      seenBy: "Maya Okafor",
    };
    const { rerender } = render(
      <DeclinedScrim
        phase={{ kind: "waiting" }}
        seat="guest"
        onJoin={vi.fn()}
        blocker={blocked}
      />,
    );
    const panel = screen.getByRole("region", {
      name: "Can't record on this device",
    });
    expect(panel).toHaveFocus();
    expect(panel).toHaveTextContent(
      "This browser can't record, so you can't join the take.",
    );
    expect(screen.getByText("Use another browser.")).toBeVisible();
    expect(
      screen.getByText("Maya can see that this browser can't record."),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByText("You're not being recorded.")).toBeNull();
    rerender(
      <DeclinedScrim
        phase={{ kind: "live", take: 1, clockSec: 3 }}
        seat="guest"
        onJoin={vi.fn()}
        blocker={{ ...blocked, seenBy: undefined }}
      />,
    );
    expect(panel).toHaveTextContent(
      "This take is running without you. This browser can't record.",
    );
    expect(screen.queryByText(/can see that/)).toBeNull();
    rerender(
      <DeclinedScrim
        phase={{ kind: "waiting" }}
        seat="guest"
        onJoin={vi.fn()}
        blocker={{ text: "Retry it.", action: { label: "Retry" } }}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Join recording" }),
    ).toBeEnabled();
  });

  it.each(["", "   "])(
    "keeps Join disabled with UNAVAILABLE_REASON, tabIndex=0, and matching aria-describedby for blank %j",
    async (blank) => {
      vi.spyOn(joinSheetModel, "declinedPeek").mockReturnValue({
        disabledReason: blank,
      });
      const onJoin = vi.fn();
      render(
        <DeclinedScrim
          phase={{ kind: "live", take: 1, clockSec: 0 }}
          seat="guest"
          onJoin={onJoin}
        />,
      );
      const panel = screen.getByRole("region", { name: "Not being recorded" });
      expect(panel).toHaveAttribute("tabindex", "0");
      const join = screen.getByRole("button", { name: "Join recording" });
      expect(join).toBeDisabled();
      expectTip(join, UNAVAILABLE_REASON);
      const note = screen.getByText(UNAVAILABLE_REASON);
      expect(note).toBeVisible();
      expect(join.getAttribute("aria-describedby")).toContain(note.id);
      await userEvent.click(join);
      expect(onJoin).not.toHaveBeenCalled();
    },
  );
});
