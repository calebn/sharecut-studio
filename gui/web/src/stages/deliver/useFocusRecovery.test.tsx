import { render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { useFocusRecovery } from "./useFocusRecovery";

function Stage({ off, tick = 0 }: { off: boolean; tick?: number }) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  useFocusRecovery(root);
  return (
    <div ref={setRoot} tabIndex={-1} data-testid="stage" data-tick={tick}>
      <button
        type="button"
        aria-disabled={off || undefined}
        data-focus-key="run"
        data-focus-then="cancel"
      >
        Run
      </button>
      <button type="button" data-focus-key="cancel">
        Cancel
      </button>
    </div>
  );
}

const run = () => screen.getByRole("button", { name: "Run" });
const cancel = () => screen.getByRole("button", { name: "Cancel" });

describe("useFocusRecovery", () => {
  it("leaves focus on a gated control across a render", () => {
    const view = render(<Stage off />);
    run().focus();
    view.rerender(<Stage off tick={1} />);
    expect(run()).toHaveFocus();
  });

  it("hands focus on when the focused control turns off", () => {
    const view = render(<Stage off={false} />);
    run().focus();
    view.rerender(<Stage off />);
    expect(cancel()).toHaveFocus();
  });

  it("hands focus on after gated, cleared, then pressed", () => {
    const view = render(<Stage off />);
    run().focus();
    view.rerender(<Stage off={false} />);
    view.rerender(<Stage off />);
    expect(cancel()).toHaveFocus();
  });
});
