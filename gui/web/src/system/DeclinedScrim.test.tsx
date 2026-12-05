import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { DeclinedScrim } from "./DeclinedScrim";
import * as joinSheetModel from "./joinSheetModel";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("DeclinedScrim", () => {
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
      expect(join).toHaveAttribute("title", UNAVAILABLE_REASON);
      const note = screen.getByText(UNAVAILABLE_REASON);
      expect(note).toBeVisible();
      expect(join.getAttribute("aria-describedby")).toContain(note.id);
      await userEvent.click(join);
      expect(onJoin).not.toHaveBeenCalled();
    },
  );
});
