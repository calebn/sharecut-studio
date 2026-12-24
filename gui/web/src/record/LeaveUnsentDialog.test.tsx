import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LeaveUnsentDialog } from "./LeaveUnsentDialog";

const actions = { onFinishSending: vi.fn(), onLeaveLater: vi.fn() };

describe("LeaveUnsentDialog", () => {
  it("speaks about the recording by default", () => {
    render(<LeaveUnsentDialog open {...actions} />);
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      "Part of your recording is still on this device. The host doesn’t have it yet.",
    );
    expect(
      screen.getByRole("button", { name: "Leave and finish later" }),
    ).toBeInTheDocument();
  });

  it("takes other text and another leave label", () => {
    render(
      <LeaveUnsentDialog
        open
        {...actions}
        text="Something else is unsent."
        leaveLabel="Leave anyway"
      />,
    );
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      "Something else is unsent.",
    );
    expect(
      screen.getByRole("button", { name: "Leave anyway" }),
    ).toBeInTheDocument();
  });
});
