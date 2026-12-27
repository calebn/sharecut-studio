import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PHONE_MQ } from "../../hooks/useViewportClass";
import { ModelsContext } from "../../models/useModels";
import { VideoStudioHost } from "../../panels/VideoStudioHost";
import { useDawStore } from "../../state/dawStore";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { Sheet } from "../../system/Sheet";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { notesNaming } from "../../test/readableText";
import {
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import { Button } from "../../ui";
import { RecordMoreSheet, type RecordMoreSheetProps } from "./RecordMoreSheet";

// Read before the tests, so none of them waits for its first import.
await import("../../panels/VideoStudio");

const PROPS: RecordMoreSheetProps = {
  open: true,
  onClose: vi.fn(),
  busy: false,
  upload: {
    acked: 0,
    total: 0,
    fileAck: false,
    landed: false,
    landFailed: false,
    takes: new Map(),
    remote: [],
    notRecorded: null,
    reclaimFailed: false,
    uploading: false,
    pending: false,
    recoverable: false,
    error: null,
    segments: [],
  },
  keeperActions: undefined,
  stopped: false,
  onResumeUpload: vi.fn(),
  removedInvite: false,
  onInvite: vi.fn(),
  guestsSeeNotes: true,
  onGuestsSeeNotesChange: vi.fn(),
  preRollEnabled: true,
  onPreRollChange: vi.fn(),
  onDevices: vi.fn(),
  onRoomTone: vi.fn(),
  micOn: true,
  onMicChange: vi.fn(),
};

function sheet(overrides: Partial<RecordMoreSheetProps> = {}) {
  return render(<RecordMoreSheet {...PROPS} {...overrides} />);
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

describe("RecordMoreSheet Video studio", () => {
  const studio = () => screen.queryByRole("button", { name: "Video studio…" });
  const shell = (phone: boolean) =>
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: phone && query === PHONE_MQ,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));

  beforeEach(() => {
    useDawStore.setState({ programSession: emptyProgramSession("/ep") });
  });
  afterEach(() => {
    useDawStore.setState({
      programSession: null,
      project: null,
      projectPath: "",
    });
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("opens the studio on a phone, whose dock has no room for its button", () => {
    shell(true);
    const onClose = vi.fn();
    sheet({ onClose });
    fireEvent.click(studio()!);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().programSession?.studioOpen).toBe(true);
  });

  it("puts the keyboard in the studio over Comments, and Escape takes it back to More", async () => {
    shell(true);
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      Response.json({ visible: false, cameras: [] }),
    );
    useDawStore
      .getState()
      .hydrate("/ep", minimalProject({ tracks: [sampleTrack({ id: "t1" })] }));
    const video = {
      ...modelsApi({ status: modelStatus(registryRows()) }),
      video: true,
    };
    function Stage({ comments }: { comments: boolean }) {
      const [more, setMore] = useState(false);
      const [open, setOpen] = useState(true);
      return (
        <ModelsContext.Provider value={video}>
          <div data-daw-app-chrome>
            <Button onClick={() => setMore(true)}>More</Button>
            <VideoStudioHost />
          </div>
          <Sheet
            form="bottom"
            title="Comments"
            open={comments && open}
            onClose={() => setOpen(false)}
          >
            Comments here
          </Sheet>
          <RecordMoreSheet
            {...PROPS}
            open={more}
            onClose={() => setMore(false)}
          />
        </ModelsContext.Provider>
      );
    }
    const view = render(<Stage comments={false} />);
    await screen.findByRole("button", { name: "Video" });
    const opener = screen.getByRole("button", { name: "More" });
    const there = () => screen.queryByRole("dialog", { name: "Video studio" });
    const round = async () => {
      await userEvent.click(opener);
      await userEvent.click(studio()!);
      const dialog = there();
      await waitFor(() =>
        expect(dialog).toContainElement(
          document.activeElement as HTMLElement | null,
        ),
      );
      await userEvent.keyboard("{Escape}");
      expect(there()).toBeNull();
      expect(opener).toHaveFocus();
    };
    await round();
    // The phone is turned, and Comments opens for the first time.
    view.rerender(<Stage comments />);
    await round();
    expect(screen.getByRole("dialog", { name: "Comments" })).toBeVisible();
  });

  it("isn't there on a computer, or without video", () => {
    shell(false);
    const view = sheet();
    expect(studio()).toBeNull();
    view.unmount();
    shell(true);
    useDawStore.setState({ programSession: null });
    sheet();
    expect(studio()).toBeNull();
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

describe("RecordMoreSheet while a setting is saving", () => {
  it("shows the wait beside both held settings and does not send another change", () => {
    const onPreRollChange = vi.fn();
    const onMicChange = vi.fn();
    sheet({ busy: true, onPreRollChange, onMicChange });
    const countdown = screen.getByRole("button", {
      name: "Quiet please countdown",
    });
    const mic = screen.getByRole("button", { name: "Record my mic" });
    for (const toggle of [countdown, mic]) {
      expect(toggle).toHaveAttribute("aria-disabled", "true");
      expect(toggle).toHaveAccessibleDescription(
        "Wait for the current action to finish.",
      );
      fireEvent.click(toggle);
    }
    expect(
      screen
        .getAllByRole("status")
        .filter(
          (status) =>
            status.textContent === "Wait for the current action to finish.",
        ),
    ).toHaveLength(1);
    expect(onPreRollChange).not.toHaveBeenCalled();
    expect(onMicChange).not.toHaveBeenCalled();
  });

  it("keeps the take-specific reasons during a temporary hold", () => {
    sheet({
      busy: true,
      preRollReason: "Only the first take counts down.",
      micReason: "Stop the take to change this.",
    });
    expect(
      screen.getByRole("button", { name: "Quiet please countdown" }),
    ).toHaveAccessibleDescription("Only the first take counts down.");
    expect(
      screen.getByRole("button", { name: "Record my mic" }),
    ).toHaveAccessibleDescription("Stop the take to change this.");
    expect(
      screen.queryByText("Wait for the current action to finish."),
    ).not.toBeInTheDocument();
  });
});

describe("RecordMoreSheet upload status", () => {
  it("says how much of the host's take was kept once it is saved", () => {
    sheet({
      stopped: true,
      kept: { keptSec: 41, takeSec: 60 },
      upload: {
        acked: 1,
        total: 1,
        fileAck: true,
        landed: true,
        landFailed: false,
        takes: new Map(),
        remote: [],
        notRecorded: null,
        reclaimFailed: false,
        reclaimMismatch: false,
        uploading: false,
        pending: false,
        recoverable: false,
        error: null,
        segments: [],
      },
    });
    expect(
      screen.getByText("Part of the take is missing. Kept 0:41 of 1:00."),
    ).toBeInTheDocument();
  });
});
