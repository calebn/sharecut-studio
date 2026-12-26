import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadCorrectionReport, waiveTranscriptRefine } from "../api";
import { TranscriptRefineRecovery } from "../inspector/TranscriptRefineRecovery";
import { waitingKit } from "../kits/fixtures";
import { KitEditorSheet, SAVING_TEXT } from "../kits/KitEditorSheet";
import { KitImportPreview } from "../kits/KitImportPreview";
import { CameraFollowsField } from "../panels/CameraFollowsField";
import { CorrectionReport } from "../panels/CorrectionReport";
import { SaveSnapshotForm } from "../panels/history/SaveSnapshotForm";
import { RecordLiveVideoPanel } from "../panels/RecordLiveVideoPanel";
import { BucketForm } from "../projectStorage/BucketForm";
import type { VideoPreflightReport } from "../record";
import { GuestInboxPanel } from "../record/GuestInboxPanel";
import { HEALTHY, insertPreview, LIBRARY } from "../segments/fixtures";
import { InsertSegmentCard } from "../stages/edit/InsertSegmentCard";
import { SaveSegmentCard } from "../stages/edit/SaveSegmentCard";
import { RecordButton } from "../system/RecordButton";
import { RecordDock } from "../system/RecordDock";
import { RenameProjectPopover } from "../system/RenameProjectPopover";
import { stubViewportShell } from "../test/viewportShell";
import { TRANSCRIPT_REFINE_REQUIRED_CODE } from "../utils/apiError";
import { BUSY_REASON } from "./disabledReason";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  waiveTranscriptRefine: vi.fn(),
  loadCorrectionReport: vi.fn(),
}));

const forever = () => new Promise<never>(() => {});

const button = (name: string | RegExp) => screen.getByRole("button", { name });

function expectNativeOff(
  element: HTMLElement,
  reason: string,
  description = reason,
) {
  expect(element).toHaveAttribute("disabled");
  expect(element).toHaveAttribute("data-tip", reason);
  expect(element).toHaveAccessibleDescription(description);
  expect(element).not.toHaveAttribute("title");
  expect(element).not.toHaveAttribute("aria-disabled");
}

beforeEach(() => {
  stubViewportShell("desktop");
  vi.mocked(waiveTranscriptRefine).mockImplementation(forever);
  vi.mocked(loadCorrectionReport).mockImplementation(forever);
});

describe("a control waiting on its own request stays natively disabled", () => {
  it("Save snapshot", async () => {
    render(
      <SaveSnapshotForm
        initialName="Draft"
        taken={[]}
        label="Name"
        submitLabel="Save"
        onSubmit={forever}
        onCancel={vi.fn()}
      />,
    );
    await userEvent.click(button("Save"));
    expectNativeOff(button("Save"), BUSY_REASON);
    expect(button("Cancel")).not.toHaveAttribute("disabled");
  });

  it("Rename project", async () => {
    render(
      <RenameProjectPopover
        open
        name="Old"
        anchorRef={{ current: document.body }}
        onRename={forever}
        onClose={vi.fn()}
      />,
    );
    const name = screen.getByRole("textbox");
    await waitFor(() => expect(name).toHaveFocus());
    await userEvent.type(name, "New{Enter}");
    expectNativeOff(button("Rename"), "Renaming the project.");
  });

  it("Connect a bucket", () => {
    render(<BucketForm onSave={forever} onCancel={vi.fn()} />);
    fireEvent.submit(screen.getByRole("form", { name: "Connect a bucket" }));
    expectNativeOff(button("Connect"), "Checking.");
    expect(button("Cancel")).toBeGated("Checking.");
  });

  it("Insert segment", async () => {
    render(
      <InsertSegmentCard
        rows={LIBRARY}
        loadError={null}
        onRetryLoad={vi.fn()}
        playheadSec={42}
        timelineEnd={600}
        loadPreview={async (request) =>
          insertPreview({ segment_id: request.segment_id, at: 0 })
        }
        onInsert={forever}
        onClose={vi.fn()}
        form="bottom"
        open
      />,
    );
    await userEvent.click(screen.getByRole("radio", { name: /Cold open/ }));
    await screen.findByText(/Preview, from the saved episode/);
    await userEvent.click(button("Insert"));
    expectNativeOff(button("Insert"), "Inserting into the episode.");
    expect(button("Cancel")).toBeGated("Inserting into the episode.");
  });

  it("Save as segment", async () => {
    render(
      <SaveSegmentCard
        summary="1 clip"
        defaultKind="other"
        onSave={forever}
        onClose={vi.fn()}
        form="bottom"
        open
      />,
    );
    const name = screen.getByRole("textbox", { name: "Name" });
    await waitFor(() => expect(name).toHaveFocus());
    await userEvent.type(name, "Intro{Enter}");
    expectNativeOff(button("Save"), "Saving to your library.");
    expect(button("Cancel")).toBeGated("Saving to your library.");
  });

  it("Save kit", async () => {
    render(
      <KitEditorSheet
        open
        onClose={vi.fn()}
        segments={[HEALTHY]}
        kits={[]}
        onSaved={vi.fn()}
        send={forever}
      />,
    );
    const name = screen.getByLabelText("Name");
    await waitFor(() => expect(name).toHaveFocus());
    await userEvent.click(button(`Add ${HEALTHY.name}`));
    await userEvent.type(name, "Weekly");
    await userEvent.click(button("Save kit"));
    expectNativeOff(button("Save kit"), SAVING_TEXT);
    expect(button("Cancel")).toBeGated(SAVING_TEXT);
  });

  it("Add to library", async () => {
    render(
      <KitImportPreview
        state={{ phase: "committing", preview: waitingKit() }}
        onAdd={vi.fn()}
        onCancel={vi.fn()}
        onChooseAgain={vi.fn()}
      />,
    );
    await screen.findByRole("dialog", { name: "Import a kit" });
    expectNativeOff(button("Adding…"), "Adding…", "");
    expect(button("Cancel")).toBeGated("Adding to your library.");
  });

  it("Send to temporary storage", async () => {
    render(
      <GuestInboxPanel
        consent={{ linkKey: "k", keysChanged: false, disclosure: "Sends it." }}
        rows={[]}
        onAccept={forever}
        onSendAgain={forever}
      />,
    );
    await userEvent.click(button("Send to temporary storage"));
    expectNativeOff(
      button("Send to temporary storage"),
      "Saving your choice",
      "Sends it.",
    );
  });

  it("Cut anyway", async () => {
    render(
      <TranscriptRefineRecovery
        projectPath="/p"
        error="blocked"
        errorCode={TRANSCRIPT_REFINE_REQUIRED_CODE}
        onRecovered={vi.fn()}
      />,
    );
    await userEvent.click(button("Cut anyway"));
    expectNativeOff(button("Cut anyway"), BUSY_REASON);
  });

  it("Show correction report", async () => {
    render(<CorrectionReport projectPath="/p" commandId="c" />);
    await userEvent.click(button("Show correction report"));
    expectNativeOff(
      button("Show correction report"),
      "Loading correction report.",
    );
  });
});

describe("other call paths of the shared attributes", () => {
  it("Keep storage waits natively on the request it sent", () => {
    render(
      <RecordLiveVideoPanel
        videoEnabled
        roomCapabilityVideo
        participants={[]}
        preflightInput={null}
        browserKeeper={{
          preflight: {
            tier: "K1",
            recommendedRung: "720p30",
            rungSelection: { rung: { label: "720p30" } },
            storage: { persisted: false, sufficientForExpectedTake: true },
            capabilities: { tier: "K1" },
          } as unknown as VideoPreflightReport,
          tier: null,
          badge: null,
          status: null,
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
          onRequestPersist: vi.fn(),
          persisting: true,
        }}
      />,
    );
    expectNativeOff(button("Saving…"), "Requesting persistent storage.");
  });

  it("Stop on a paused take, described by the dock note", () => {
    render(
      <RecordDock
        seat="host"
        record={{
          face: "paused",
          busy: true,
          onStart: vi.fn(),
          onStop: vi.fn(),
        }}
      />,
    );
    expect(button("Stop take")).toBeGated(BUSY_REASON);
    expect(button("Stop take")).toHaveAccessibleDescription(BUSY_REASON);
  });

  it("the record button while a command is in flight", () => {
    render(
      <RecordButton face="idle" busy onStart={vi.fn()} onStop={vi.fn()} />,
    );
    expect(button("Record")).toBeGated(BUSY_REASON);
  });

  it("the camera Follows select", () => {
    render(
      <CameraFollowsField
        cameraId="cam"
        name="Side cam"
        followsTrackId="a"
        trackOptions={[
          { id: "a", speaker: "Ann", label: "Ann" },
          { id: "b", speaker: "Ben", label: "Ben" },
        ]}
        disabledReason="Wait for the scan."
      />,
    );
    const select = screen.getByRole("combobox");
    expectNativeOff(select, "Wait for the scan.");
  });
});
