import { beforeEach, describe, expect, it, vi } from "vitest";
import { undoHistory } from "../api";
import { submitDocumentCommand } from "../api/documentEdits";
import { activateDocumentScope } from "../document/authorityState";
import { makeRangeTarget } from "../edit/rangeSelection";
import { submitQueuedDocumentCommand } from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { clipsSelection, selectedClipIdsOf } from "../state/selection";
import { applyServerSnapshot } from "../test/applyServerSnapshot";
import { noComposer } from "../test/composerStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type { HistoryEntryId, Selection } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import { _resetHistoryMovesForTests } from "./history";
import {
  _resetConsumedRangeForTests,
  rememberConsumedRange,
} from "./rangeUndo";
import { registerDawCommands } from "./register";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  undoHistory: vi.fn(),
}));
vi.mock("../api/documentEdits", async (orig) => ({
  ...(await orig<typeof import("../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));
vi.mock("../services/commandQueue", async (orig) => ({
  ...(await orig<typeof import("../services/commandQueue")>()),
  submitQueuedDocumentCommand: vi.fn(),
}));
vi.mock("./trackMix", async (orig) => ({
  ...(await orig<typeof import("./trackMix")>()),
  flushPendingMix: vi.fn(async () => {}),
}));

const head = (id: string) => id as HistoryEntryId;

function projectWith(
  clips: ReturnType<typeof clipRow>[],
  headId: string,
): ReturnType<typeof minimalProject> {
  const project = minimalProject({
    render_status: {
      needs_rerender: false,
      reconciliation: { stale: false },
      premix: { exists: true },
    },
    tracks: [sampleTrack({ id: "host", range_media_seal: "host" })],
    clips: { tracks: { host: clips }, clip_count: clips.length },
  });
  return {
    ...project,
    history: { ...project.history, head_id: head(headId), can_undo: true },
  };
}

/** Two words on the host, at 5.1 to 6 s and 14 to 14.9 s. */
function withWords(
  project: ReturnType<typeof minimalProject>,
): ReturnType<typeof minimalProject> {
  return {
    ...project,
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          start: 5.1,
          end: 14.9,
          text: "one two",
          words: [
            {
              text: "one",
              start: 5.1,
              end: 6,
              timeline_start: 5.1,
              timeline_end: 6,
              word_index: 0,
            },
            {
              text: "two",
              start: 14,
              end: 14.9,
              timeline_start: 14,
              timeline_end: 14.9,
              word_index: 1,
            },
          ],
        },
      ],
    },
  };
}
const words: Selection = {
  kind: "transcriptRange",
  trackId: "host",
  startWordIndex: 0,
  endWordIndex: 1,
};

const whole = clipRow({
  id: "c1",
  track_id: "host",
  source_id: null,
  source_start: 0,
  source_end: 20,
  timeline_start: 0,
  timeline_end: 20,
});
const before = withWords(projectWith([whole], "h-before"));
const target = makeRangeTarget(before, [{ start: 5, end: 15 }], ["host"])!;
const range: Selection = { kind: "range", target };

function piece(id: string, start: number, end: number) {
  return clipRow({
    id,
    track_id: "host",
    source_id: null,
    source_start: start,
    source_end: end,
    timeline_start: start,
    timeline_end: end,
  });
}
const afterSplit = withWords(
  projectWith(
    [piece("c1", 0, 5), piece("c2", 5, 15), piece("c3", 15, 20)],
    "h-split",
  ),
);
const afterCut = projectWith([piece("c1", 0, 5), piece("c3", 5, 10)], "h-cut");

/** The server's undo: the project is back where it was before the edit. */
function serverUndoes(landed = "h-before") {
  vi.mocked(undoHistory).mockImplementation(async () => {
    useDawStore.setState({ project: before });
    return head(landed);
  });
}

const selection = () => useDawStore.getState().selection;

beforeEach(() => {
  vi.mocked(undoHistory).mockReset();
  vi.mocked(submitDocumentCommand).mockReset();
  vi.mocked(submitQueuedDocumentCommand).mockReset();
  _resetHistoryMovesForTests();
  _resetConsumedRangeForTests();
  activateDocumentScope("/tmp/ep");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    project: before,
    stage: "edit",
    guestMode: null,
    shareCapabilities: null,
    frozenReview: false,
    projectEpoch: 1,
    selection: range,
    rangeArmed: false,
    rangeDraft: null,
    rangeBusy: false,
    joinMutationInFlight: false,
    shellBreakpoint: "desktop",
    feedbackToast: null,
    sourcePreview: null,
    ...noComposer,
  });
  applyServerSnapshot({ server_seq: 1, project: before });
});

describe("Undo brings back the range a Cut or Split consumed (#3505)", () => {
  it("selects the range again when the toast undoes a range Cut", async () => {
    vi.mocked(submitDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterCut });
      return { type: "Applied", history_head_id: "h-cut" };
    });
    expect(await execute("range.cut", {}, { skipWhen: true })).toEqual({
      status: "ok",
    });
    expect(selection()).toBeNull();
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h-cut");

    serverUndoes();
    expect(await execute("history.undo", { expectedHeadId: "h-cut" })).toEqual({
      status: "ok",
    });
    expect(selection()).toEqual(range);
  });

  it("reveals the restored range on both surfaces", async () => {
    vi.mocked(submitDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterCut });
      return { type: "Applied", history_head_id: "h-cut" };
    });
    await execute("range.cut", {}, { skipWhen: true });
    useDawStore.setState({ linkedReveal: null });

    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });

    const request = useDawStore.getState().linkedReveal;
    expect(request).toMatchObject({
      subject: "selection",
      shownOn: [],
      stage: "edit",
    });
    expect(request?.force ?? false).toBe(false);
    expect(request?.selection).toBe(selection());
  });

  it("makes no reveal request when Undo restores nothing", async () => {
    useDawStore.setState({ selection: null, linkedReveal: null });
    vi.mocked(undoHistory).mockImplementation(async () => head("h-before"));
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(useDawStore.getState().linkedReveal).toBeNull();
  });

  it("leaves Select a range refusing over the range Undo brought back", async () => {
    vi.mocked(submitDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterCut });
      return { type: "Applied", history_head_id: "h-cut" };
    });
    await execute("range.cut", {}, { skipWhen: true });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toEqual(range);
    expect(await execute("range.arm")).toEqual({
      status: "disabled",
      reason: "A range is already selected",
    });
    expect(useDawStore.getState().rangeArmed).toBe(false);
    expect(selection()).toEqual(range);
  });

  it("selects the range again in place of the pieces a range Split selected", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterSplit });
      return {
        history_head_id: "h-split",
        split_outcome: {
          kind: "split",
          times: [5, 15],
          pieces: [{ track_id: "host", clip_id: "c2" }],
        },
        command: { payload: { result: { operation: "split_clips_at" } } },
      };
    });
    expect(await execute("edit.split", {}, { skipWhen: true })).toEqual({
      status: "ok",
    });
    expect(
      vi.mocked(submitQueuedDocumentCommand).mock.calls[0]?.[2],
    ).toMatchObject({
      at_time: 5,
      extra_at_times: [15],
    });
    expect(selectedClipIdsOf(selection())).toEqual(["c2"]);

    serverUndoes();
    expect(
      await execute("history.undo", { expectedHeadId: "h-split" }),
    ).toEqual({ status: "ok" });
    expect(selection()).toEqual(range);
  });

  it("selects the words again when Undo reverts a Split of them", async () => {
    useDawStore.setState({ selection: words });
    vi.mocked(submitQueuedDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterSplit });
      return {
        history_head_id: "h-split",
        split_outcome: {
          kind: "split",
          times: [5.1, 14.9],
          pieces: [{ track_id: "host", clip_id: "c2" }],
        },
        command: { payload: { result: { operation: "split_clips_at" } } },
      };
    });
    expect(await execute("edit.split", {}, { skipWhen: true })).toEqual({
      status: "ok",
    });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-split" });
    expect(selection()).toEqual(words);
  });

  it("selects the words again when Undo reverts a Cut of them", async () => {
    useDawStore.setState({ selection: words });
    vi.mocked(submitDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterCut });
      return { type: "Applied", history_head_id: "h-cut" };
    });
    expect(await execute("range.cut", {}, { skipWhen: true })).toEqual({
      status: "ok",
    });
    expect(selection()).toBeNull();
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toEqual(words);
  });

  describe("when the Undo lands before the project's words", () => {
    const shell = (project: typeof before) => ({
      ...project,
      transcript: {
        ...project.transcript!,
        utterances: project.transcript!.utterances.map(
          ({ words: _words, ...row }) => row,
        ),
      },
      meta: {
        ...project.meta,
        hydration: { transcript_words: false, history_groups: true },
      },
    });

    beforeEach(async () => {
      rememberConsumedRange(head("h-cut"), words);
      useDawStore.setState({ project: afterCut, selection: null });
      vi.mocked(undoHistory).mockImplementation(async () => {
        useDawStore.setState({ project: shell(before) });
        return head("h-before");
      });
      await execute("history.undo", { expectedHeadId: "h-cut" });
      expect(selection()).toBeNull();
    });

    it("selects the words again once they land", () => {
      useDawStore.setState({ project: before });
      expect(selection()).toEqual(words);
      useDawStore.setState({ selection: null });
      expect(selection()).toBeNull();
    });

    it("leaves what the person selected meanwhile", () => {
      const chosen = clipsSelection([{ id: "c1", trackId: "host" }]);
      useDawStore.setState({ selection: chosen });
      useDawStore.setState({ project: before });
      expect(selection()).toBe(chosen);
    });

    it("selects nothing once the history has moved on", () => {
      useDawStore.setState({ project: shell(afterSplit) });
      useDawStore.setState({ project: before });
      expect(selection()).toBeNull();
    });
  });

  it("leaves a selection the person made after the edit", async () => {
    rememberConsumedRange(head("h-cut"), range);
    const chosen = clipsSelection([{ id: "c1", trackId: "host" }]);
    useDawStore.setState({ project: afterCut, selection: chosen });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toBe(chosen);
  });

  it("leaves a range the person is drawing", async () => {
    rememberConsumedRange(head("h-cut"), range);
    const draft = { start: 1, end: 3, trackIds: ["host"] };
    useDawStore.setState({
      project: afterCut,
      selection: null,
      rangeArmed: true,
      rangeDraft: draft,
    });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toBeNull();
    expect(useDawStore.getState()).toMatchObject({
      rangeArmed: true,
      rangeDraft: draft,
    });
  });

  it("does not bring a range back after a Split at the playhead", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockImplementation(async () => {
      useDawStore.setState({ project: afterSplit });
      return {
        history_head_id: "h-split",
        split_outcome: {
          kind: "split",
          times: [10],
          pieces: [{ track_id: "host", clip_id: "c2" }],
        },
        command: { payload: { result: { operation: "split_clips_at" } } },
      };
    });
    await execute(
      "edit.bladeCut",
      { atTime: 10, trackIds: ["host"] },
      { skipWhen: true },
    );
    useDawStore.setState({ selection: null });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-split" });
    expect(selection()).toBeNull();
  });

  it("waits for the undo of its own edit, not a later one", async () => {
    rememberConsumedRange(head("h-cut"), range);
    useDawStore.setState({ project: afterCut, selection: null });
    serverUndoes("h-cut");
    await execute("history.undo", { expectedHeadId: "h-later" });
    expect(selection()).toBeNull();

    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toEqual(range);
  });

  it("restores nothing once another project is open", async () => {
    rememberConsumedRange(head("h-cut"), range);
    useDawStore.setState({
      project: afterCut,
      selection: null,
      projectEpoch: 2,
    });
    serverUndoes();
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toBeNull();
  });

  it("restores nothing when the range no longer fits the timeline", async () => {
    rememberConsumedRange(head("h-cut"), range);
    useDawStore.setState({ project: afterCut, selection: null });
    vi.mocked(undoHistory).mockResolvedValue(head("h-before"));
    await execute("history.undo", { expectedHeadId: "h-cut" });
    expect(selection()).toBeNull();
  });

  it("restores nothing when the Undo is refused", async () => {
    rememberConsumedRange(head("h-cut"), range);
    useDawStore.setState({ project: afterCut, selection: null });
    vi.mocked(undoHistory).mockRejectedValue(new Error("offline"));
    await execute("history.undo", { expectedHeadId: "h-cut" }).catch(() => {});
    expect(selection()).toBeNull();
  });
});
