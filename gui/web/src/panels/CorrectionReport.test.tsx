import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { loadCorrectionReport } from "../api";
import { expectNoA11yViolations } from "../test/a11y";
import { CorrectionReport } from "./CorrectionReport";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  loadCorrectionReport: vi.fn(),
}));

it("loads only on request and retries unavailable details without replaying an edit", async () => {
  const load = vi.mocked(loadCorrectionReport);
  load.mockReset();
  load
    .mockResolvedValueOnce({ report_status: "unavailable" })
    .mockResolvedValueOnce({
      report_status: "available",
      report: { glossary: { count: 1 }, deferred_queue: [{ text: "hello" }] },
    });
  const { container } = render(
    <CorrectionReport projectPath="/episode" commandId="edit-1" />,
  );
  expect(load).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "Show correction report" }),
  );
  await screen.findByText(
    "The correction report is unavailable. The edit is saved.",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Retry correction report" }),
  );
  await screen.findByRole("button", { name: "Hide correction report" });
  expect(screen.getByText(/deferred_queue/)).toHaveTextContent("hello");
  expect(load.mock.calls).toEqual([
    ["/episode", "edit-1"],
    ["/episode", "edit-1"],
  ]);
  await expectNoA11yViolations(container);
});
