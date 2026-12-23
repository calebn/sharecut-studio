import { beforeEach, describe, expect, it } from "vitest";
import { applyDocumentResult } from "../document/applyDocumentUpdate";
import {
  activateDocumentScope,
  resetDocumentAuthority,
} from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import { minimalProject, pendingEditView } from "../test/fixtures";
import {
  bulkReviewHeldMessage,
  capturePendingReview,
  finishPendingReview,
  heldReasonText,
  pendingReviewFeedback,
  type ReviewOutcome,
} from "./pendingReviewPass";

const waiting = (id: string, track: string, extra = {}) =>
  pendingEditView({
    id,
    track_id: track,
    track_ids: [track],
    review_required: true,
    ...extra,
  });

describe("pending review selection ownership", () => {
  const path = "/tmp/review.json";
  const edit = waiting("reviewed", "host");
  const selection = { kind: "pending" as const, id: edit.id, trackId: "host" };
  const completed = { queued: false, count: 1, historyHead: null } as const;

  beforeEach(() => {
    resetDocumentAuthority();
    useDawStore
      .getState()
      .hydrate(path, minimalProject({ pending_edits: [edit] }));
    activateDocumentScope(path);
    useDawStore.getState().setSelection(selection, null);
    useDawStore.setState({ feedbackToast: null, statusAnnouncement: "" });
  });

  function adoptEmpty() {
    applyDocumentResult(
      {
        snapshot: {
          server_seq: 1,
          project: minimalProject({ pending_edits: [] }),
        },
      },
      activateDocumentScope(path),
    );
  }

  it.each<ReviewOutcome>([
    { queued: false, count: 0, historyHead: null },
    { queued: true, count: null, historyHead: null },
  ])(
    "retains selection through later adoption for queued=$queued and count=$count",
    (outcome) => {
      const capture = capturePendingReview("approve", path, edit);
      finishPendingReview(capture, outcome);
      expect(useDawStore.getState().selection).toBe(selection);
      adoptEmpty();
      expect(useDawStore.getState().project?.pending_edits).toEqual([]);
      expect(useDawStore.getState().selection).toBe(selection);
    },
  );

  it("does not give bulk completion ownership of the selected edit", () => {
    const capture = capturePendingReview("approve", path);
    adoptEmpty();
    finishPendingReview(capture, completed);
    expect(useDawStore.getState().selection).toBe(selection);
  });

  it.each(["selection", "path", "epoch", "scope", "edit"] as const)(
    "ignores completion after the captured %s changes",
    (change) => {
      const capture = capturePendingReview("approve", path, edit);
      const state = useDawStore.getState();
      if (change === "selection") state.setSelection({ ...selection }, null);
      if (change === "path")
        useDawStore.setState({ projectPath: "/tmp/other.json" });
      if (change === "epoch")
        useDawStore.setState({ projectEpoch: state.projectEpoch + 1 });
      if (change === "scope") resetDocumentAuthority();
      if (change === "edit")
        useDawStore.setState({
          project: minimalProject({
            pending_edits: [{ ...edit, type: "mute" }],
          }),
        });
      const currentSelection = useDawStore.getState().selection;
      finishPendingReview(capture, completed);
      expect(useDawStore.getState().selection).toBe(currentSelection);
      expect(useDawStore.getState().feedbackToast).toBeNull();
    },
  );
});

describe("pendingReviewFeedback", () => {
  it("announces completed approval with its exact history head", () => {
    const head = "abc" as import("../types/project").HistoryEntryId;
    expect(
      pendingReviewFeedback("approve", {
        queued: false,
        count: 2,
        historyHead: head,
        held: [],
      }),
    ).toEqual({
      message: "Approved 2 pending edits",
      undo: head,
    });
  });

  it("forwards droppedChapterTitles through pendingReviewFeedback and finishPendingReview", () => {
    const head = "h-drop" as import("../types/project").HistoryEntryId;
    const path = "/tmp/review.json";
    useDawStore.getState().hydrate(path, minimalProject({ pending_edits: [] }));
    const capture = capturePendingReview("approve", path);
    finishPendingReview(capture, {
      queued: false,
      count: 2,
      historyHead: head,
      held: [{ id: "h1", label: "Cut 1", reason: "unsure_word" }],
      droppedChapterTitles: ["Intro", ""],
    });
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      'Applied 2, held 1. Cut 1 is held: It has a word we\'re not sure of. Check the word first, then cut. Removed chapters: "Intro", A chapter',
    );
    expect(useDawStore.getState().feedbackToast?.droppedChapterTitles).toEqual([
      "Intro",
      "",
    ]);
  });
});

describe("bulk done message", () => {
  it.each([
    ["approve", 1, "Approved 1 pending edit"],
    ["approve", 4, "Approved 4 pending edits"],
    ["reject", 2, "Rejected 2 pending edits"],
  ] as const)("%s %i", (action, count, message) => {
    expect(
      pendingReviewFeedback(action, {
        queued: false,
        count,
        historyHead: null,
      })?.message,
    ).toBe(message);
  });
});

describe("heldReasonText", () => {
  it("sends an unsure-word hold to the word check and passes other reasons through", () => {
    expect(heldReasonText("unsure_word")).toBe(
      "It has a word we're not sure of. Check the word first, then cut.",
    );
    expect(heldReasonText("other")).toBe("other");
  });
});

describe("a held de-bleed that started a job", () => {
  const running = {
    id: "cmd_1",
    label: "Remove bleed",
    reason: "Removing bleed in the background",
    code: "running",
  };
  const started = "Removing bleed in the background. You can keep working.";

  it("is not reported as held", () => {
    expect(bulkReviewHeldMessage(0, [running])).toBe(started);
    expect(bulkReviewHeldMessage(2, [running])).toBe(
      `Applied 2 pending edits. ${started}`,
    );
    expect(
      pendingReviewFeedback("approve", {
        queued: false,
        count: 0,
        historyHead: null,
        held: [running],
      }),
    ).toEqual({ message: started, undo: null });
  });

  it("leads with the running sentence when nothing was applied", () => {
    expect(
      bulkReviewHeldMessage(0, [
        running,
        {
          id: "e2",
          label: "Turn off bleed removal",
          reason: "Another job is running",
          code: "job_slot_busy",
        },
      ]),
    ).toBe(
      `${started} Turn off bleed removal is held: This did not start because a job was still running. Approve again when that job ends.`,
    );
  });

  it("drops the count and name when one coded item was refused alone", () => {
    const busy = {
      id: "e2",
      label: "Turn off bleed removal",
      reason: "raw server words",
      code: "job_slot_busy",
    };
    const reason =
      "This did not start because a job was still running. Approve again when that job ends.";
    expect(bulkReviewHeldMessage(0, [busy])).toBe(reason);
    expect(bulkReviewHeldMessage(1, [busy])).toBe(
      `Applied 1, held 1. Turn off bleed removal is held: ${reason}`,
    );
    expect(bulkReviewHeldMessage(0, [busy, { ...busy, id: "e3" }])).toBe(
      `Applied 0, held 2. Turn off bleed removal is held: ${reason} Turn off bleed removal is held: ${reason}`,
    );
    expect(
      bulkReviewHeldMessage(0, [{ id: "e4", label: "Cut", reason: "x" }]),
    ).toBe("Applied 0, held 1. Cut is held: x.");
  });

  it("is named after the cuts that stayed held", () => {
    expect(
      bulkReviewHeldMessage(1, [
        { id: "e2", label: "Dani's cut", reason: "x" },
        running,
      ]),
    ).toBe(`Applied 1, held 1. Dani's cut is held: x. ${started}`);
  });
});
