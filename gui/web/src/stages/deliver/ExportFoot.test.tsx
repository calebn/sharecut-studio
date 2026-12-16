import { act, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import { NEVER, RUNNING } from "./deliverFixture";
import type { ExportState } from "./deliverLogic";
import { ExportFoot } from "./ExportFoot";
import { useFocusRecovery } from "./useFocusRecovery";

function Stage({ exportState }: { exportState: ExportState }) {
  const [root, setRoot] = useState<HTMLDivElement | null>(null);
  useFocusRecovery(root);
  return (
    <div ref={setRoot} className="dv-stage" tabIndex={-1}>
      <ExportFoot
        exportState={exportState}
        onExport={vi.fn()}
        onCancel={vi.fn()}
      />
    </div>
  );
}

describe("ExportFoot", () => {
  it("is the Export region with one Export at rest", async () => {
    const { container } = render(<Stage exportState={NEVER} />);
    const foot = screen.getByRole("region", { name: "Export" });
    expect(within(foot).getByRole("button", { name: "Export" })).toBeVisible();
    expect(
      within(foot).queryByRole("button", { name: "Cancel export" }),
    ).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("shows the running row with Cancel export, keyed for focus", () => {
    render(<Stage exportState={RUNNING} />);
    const cancel = screen.getByRole("button", { name: "Cancel export" });
    expect(cancel).toHaveTextContent("Cancel export");
    expect(cancel).toHaveAttribute("data-focus-key", "export:cancel");
    expect(screen.getByRole("progressbar")).toBeVisible();
  });

  it("shows Try again to export in the foot after failure", () => {
    render(<Stage exportState={{ phase: "failed", cause: "Disk full" }} />);
    const retry = screen.getByRole("button", { name: "Try again to export" });
    expect(retry).toHaveTextContent("Try again");
    expect(retry).toHaveAttribute("data-focus-key", "export:run");
  });

  it("names a failed cancel under the running row", () => {
    render(
      <Stage
        exportState={{ ...RUNNING, cancelError: "busy" } as ExportState}
      />,
    );
    expect(screen.getByText("Cancel failed: busy")).toBeVisible();
  });

  it("moves focus from Export to Cancel export as the job starts, and back as it ends", () => {
    const view = render(<Stage exportState={NEVER} />);
    screen.getByRole("button", { name: "Export" }).focus();
    act(() => view.rerender(<Stage exportState={RUNNING} />));
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Cancel export" }),
    );
    act(() => view.rerender(<Stage exportState={NEVER} />));
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Export" }),
    );
  });
});
