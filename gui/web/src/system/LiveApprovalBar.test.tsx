import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { LiveApprovalBar } from "./LiveApprovalBar";

describe("LiveApprovalBar", () => {
  it("renders guest Approve, Approved + Withdraw, and Changed since approved + Re-approve states with zero axe violations", async () => {
    const onApprove = vi.fn();
    const onClear = vi.fn();

    const { container, rerender } = render(
      <LiveApprovalBar
        model={{
          kind: "guest",
          status: "none",
          canApprove: true,
          reviewerLabel: null,
          busy: false,
          onApprove,
          onClear,
        }}
      />,
    );
    await expectNoA11yViolations(container);
    fireEvent.click(screen.getByRole("button", { name: "Approve episode" }));
    expect(onApprove).toHaveBeenCalledTimes(1);

    rerender(
      <LiveApprovalBar
        model={{
          kind: "guest",
          status: "approved",
          canApprove: true,
          reviewerLabel: "Sam",
          busy: false,
          onApprove,
          onClear,
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("Approved")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
    expect(onClear).toHaveBeenCalledTimes(1);

    rerender(
      <LiveApprovalBar
        model={{
          kind: "guest",
          status: "changed_since_approved",
          canApprove: true,
          reviewerLabel: "Sam",
          busy: false,
          onApprove,
          onClear,
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("Changed since approved")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Re-approve episode" }));
    expect(onApprove).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
    expect(onClear).toHaveBeenCalledTimes(2);
  });

  it("hides action buttons for a read-only Viewer guest", async () => {
    const { container } = render(
      <LiveApprovalBar
        model={{
          kind: "guest",
          status: "approved",
          canApprove: false,
          reviewerLabel: "Sam",
          busy: false,
          onApprove: vi.fn(),
          onClear: vi.fn(),
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("Approved")).toBeInTheDocument();
    expect(
      screen.getByText("Episode approved for the current cut"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("renders host Approved and Changed since approved summaries and Clear button with zero axe violations", async () => {
    const onClear = vi.fn();
    const { container, rerender } = render(
      <LiveApprovalBar
        model={{
          kind: "host",
          status: "approved",
          approvedCount: 1,
          changedCount: 0,
          approvals: [
            {
              share_id: "s1",
              reviewer_label: "Sam",
              reviewer_role: "commenter",
              status: "approved",
              approved_edit_head_id: "h1",
              approved_at: "2026-12-17T00:00:00Z",
            },
          ],
          busy: false,
          onClear,
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("Approved")).toBeInTheDocument();
    expect(screen.getByText("Approved by Sam")).toBeInTheDocument();

    rerender(
      <LiveApprovalBar
        model={{
          kind: "host",
          status: "changed_since_approved",
          approvedCount: 1,
          changedCount: 1,
          approvals: [
            {
              share_id: "s1",
              reviewer_label: "Sam",
              reviewer_role: "commenter",
              status: "changed_since_approved",
              approved_edit_head_id: "h1",
              approved_at: "2026-12-17T00:00:00Z",
            },
            {
              share_id: "s2",
              reviewer_label: "Pat",
              reviewer_role: "editor",
              status: "approved",
              approved_edit_head_id: "h2",
              approved_at: "2026-12-17T00:05:00Z",
            },
          ],
          busy: false,
          onClear,
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("Changed since approved")).toBeInTheDocument();
    expect(
      screen.getByText("1 changed since approved · 1 current"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });

  it("renders source-term changed bands and pinned version labels with zero axe violations", async () => {
    const bands = [
      {
        track_id: "host",
        track_label: "Host",
        kind: "audio" as const,
        source_id: "src-h",
        source: "raw/host.wav",
        source_intervals: [[2, 4]],
        summary: "Host · raw/host.wav 0:02-0:04",
      },
      {
        track_id: "guest",
        track_label: "Guest",
        kind: "level_fx" as const,
        source_id: null,
        source: null,
        source_intervals: [],
        summary: "Guest: level/FX changed",
      },
      {
        track_id: "t3",
        track_label: "Music",
        kind: "timing" as const,
        source_id: null,
        source: null,
        source_intervals: [],
        summary: "Music: timing changed",
      },
      {
        track_id: "t4",
        track_label: "Extra",
        kind: "audio" as const,
        source_id: "src-4",
        source: "raw/extra.wav",
        source_intervals: [[8, 9]],
        summary: "Extra · raw/extra.wav 0:08-0:09",
      },
    ];
    const { container, rerender } = render(
      <LiveApprovalBar
        model={{
          kind: "host",
          status: "changed_since_approved",
          approvedCount: 0,
          changedCount: 1,
          changedBands: bands,
          approvals: [
            {
              share_id: "s1",
              reviewer_label: "Sam",
              reviewer_role: "commenter",
              status: "changed_since_approved",
              approved_edit_head_id: "h1",
              approved_at: "2026-12-17T00:00:00Z",
              changed_bands: bands,
            },
          ],
          busy: false,
          onClear: vi.fn(),
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(
      screen.getByText(
        "Host · raw/host.wav 0:02-0:04 · Guest: level/FX changed · Music: timing changed (+1 more)",
      ),
    ).toBeInTheDocument();

    rerender(
      <LiveApprovalBar
        model={{
          kind: "guest",
          status: "approved",
          canApprove: true,
          reviewerLabel: "Alex",
          pinned: true,
          versionId: "v1",
          versionLabel: "Cut 1",
          busy: false,
          onApprove: vi.fn(),
          onClear: vi.fn(),
        }}
      />,
    );
    await expectNoA11yViolations(container);
    expect(screen.getByText("You approved Cut 1")).toBeInTheDocument();
  });
});
