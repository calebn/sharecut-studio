import { beforeEach, describe, expect, it, vi } from "vitest";
import type { EditFacts } from "../edit/editSelection";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, wordsPlayingAt } from "../test/fixtures";
import { executePointerCommand } from "./pointer";
import { recordBarItem, recordOver } from "./recordVerbs";

vi.mock("./pointer", () => ({
  executePointerCommand: vi.fn(async () => ({ status: "ok" })),
}));

const PATH = "/tmp/p.json";

const facts = (over: Partial<EditFacts> = {}) =>
  ({
    kind: "range",
    count: 1,
    span: { start: 1, end: 3, trackIds: ["t1"] },
    ...over,
  }) as EditFacts;

beforeEach(() => {
  vi.mocked(executePointerCommand).mockClear();
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      timeline_duration_sec: 10,
      clips: {
        clip_count: 1,
        tracks: {
          t1: [
            clipRow({
              track_id: "t1",
              timeline_start: 0,
              timeline_end: 10,
              source_end: 10,
            }),
          ],
        },
      },
    }),
  );
  useDawStore.getState().setPendingRecordTarget(null);
});

describe("recordOver", () => {
  it("opens Record and parks the span as a Replace target", async () => {
    expect(await recordOver(facts())).toEqual({ status: "ok" });
    expect(executePointerCommand).toHaveBeenCalledWith("stage.record");
    expect(useDawStore.getState().pendingRecordTarget).toMatchObject({
      kind: "replace",
      from_sec: 1,
      to_sec: 3,
      track_ids: ["t1"],
    });
  });

  it("refuses a guest and parks nothing", async () => {
    useDawStore.setState({ projectPath: shareProjectKey("tok") });
    expect(await recordOver(facts())).toEqual({
      status: "disabled",
      reason: "Only the host can record",
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  it.each([
    ["no span", { span: null }],
    ["an empty span", { span: { start: 2, end: 2, trackIds: ["t1"] } }],
    ["a span on no track", { span: { start: 1, end: 3, trackIds: [] } }],
    [
      "a span past the timeline",
      { span: { start: 1, end: 30, trackIds: ["t1"] } },
    ],
  ])("refuses %s and opens nothing", async (_name, over) => {
    expect(await recordOver(facts(over as Partial<EditFacts>))).toEqual({
      status: "disabled",
      reason: "Select words or a range on the timeline first",
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  it("does not record over the time between words that were moved apart", async () => {
    useDawStore.setState((state) => ({
      project: {
        ...state.project!,
        transcript: wordsPlayingAt([5, 0, 2], "t1"),
      },
      selection: {
        kind: "transcriptRange",
        trackId: "t1",
        startWordIndex: 0,
        endWordIndex: 1,
      },
    }));
    expect(await recordOver(facts({ kind: "words" }))).toMatchObject({
      status: "disabled",
      reason: expect.stringContaining("play in different places"),
    });
    expect(executePointerCommand).not.toHaveBeenCalled();
  });

  it("parks nothing when Record does not open", async () => {
    vi.mocked(executePointerCommand).mockResolvedValueOnce({
      status: "disabled",
      reason: "Busy",
    });
    expect(await recordOver(facts())).toEqual({
      status: "disabled",
      reason: "Busy",
    });
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });
});

describe("recordBarItem", () => {
  it("says Record over for a range and Record here for a point", () => {
    expect(recordBarItem(facts(), true).label).toBe("Record over");
    expect(recordBarItem(facts(), false).label).toBe("Record here");
  });
});
