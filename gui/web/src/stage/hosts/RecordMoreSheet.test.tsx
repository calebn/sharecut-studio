import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { notesNaming } from "../../test/readableText";
import { RecordMoreSheet, type RecordMoreSheetProps } from "./RecordMoreSheet";

function sheet(overrides: Partial<RecordMoreSheetProps> = {}) {
  return render(
    <RecordMoreSheet
      open
      onClose={vi.fn()}
      busy={false}
      upload={{
        acked: 0,
        total: 0,
        fileAck: false,
        landed: false,
        landFailed: false,
        seenSegments: 0,
        reclaimFailed: false,
        uploading: false,
        pending: false,
        recoverable: false,
        error: null,
        segments: [],
      }}
      keeperActions={undefined}
      stopped={false}
      onResumeUpload={vi.fn()}
      removedInvite={false}
      onInvite={vi.fn()}
      guestsSeeNotes
      onGuestsSeeNotesChange={vi.fn()}
      preRollEnabled
      onPreRollChange={vi.fn()}
      onDevices={vi.fn()}
      onRoomTone={vi.fn()}
      micOn
      onMicChange={vi.fn()}
      {...overrides}
    />,
  );
}

describe("RecordMoreSheet Guests see comments", () => {
  it("names the toggle and its help in comments, never notes", () => {
    sheet();
    screen.getByRole("button", { name: "Guests see comments" });
    expect(
      screen.getByText(
        "Off: guests see their own comments and everyone’s markers. On: they also see other people’s comments.",
      ),
    ).toBeInTheDocument();
    expect(notesNaming(document.body)).toEqual([]);
  });
});

describe("RecordMoreSheet Quiet please countdown", () => {
  it("toggles the setting and explains it", () => {
    const onPreRollChange = vi.fn();
    sheet({ onPreRollChange });
    const toggle = screen.getByRole("button", {
      name: "Quiet please countdown",
    });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByText(
        "Counts down 3 seconds in everyone’s room before the first take. Tap Record again to start sooner.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(onPreRollChange).toHaveBeenCalledWith(false);
  });

  it("shows off, and holds once a take exists with its reason", () => {
    const onPreRollChange = vi.fn();
    sheet({
      preRollEnabled: false,
      preRollReason: "Only the first take counts down.",
      onPreRollChange,
    });
    const toggle = screen.getByRole("button", {
      name: "Quiet please countdown",
    });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(toggle).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(toggle);
    expect(onPreRollChange).not.toHaveBeenCalled();
    expect(
      screen.getAllByText("Only the first take counts down.").length,
    ).toBeGreaterThan(0);
  });
});
