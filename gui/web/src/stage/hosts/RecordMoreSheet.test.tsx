import { render, screen } from "@testing-library/react";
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
