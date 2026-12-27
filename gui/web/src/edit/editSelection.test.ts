import { describe, expect, it } from "vitest";
import {
  appliedEditRecord,
  clipRow,
  editBoundaries,
  minimalProject,
  pendingEditView,
  sampleComment,
  sampleTrack,
} from "../test/fixtures";
import type { ProjectView, Selection } from "../types/project";
import {
  type EditFacts,
  editFacts,
  selectionKind,
  selectionSpan,
} from "./editSelection";
import { makeRangeTarget } from "./rangeSelection";
import { GUEST_HISTORY_ONLY, UNDO_IN_HISTORY } from "./seam";

const clips = [
  clipRow({
    id: "a",
    track_id: "host",
    source_start: 0,
    source_end: 4,
    timeline_start: 0,
    timeline_end: 4,
  }),
  clipRow({
    id: "b",
    track_id: "host",
    source_start: 6,
    source_end: 10,
    timeline_start: 6,
    timeline_end: 10,
  }),
  clipRow({
    id: "c",
    track_id: "host",
    source_start: 12,
    source_end: 14,
    timeline_start: 12,
    timeline_end: 14,
  }),
];

const cutaway = (trackId: string, sourceId: string | null) => ({
  track_id: trackId,
  source_id: sourceId,
  word_index: -2,
  text: "um",
  start: 4.2,
  end: 5,
});

function project(overrides: Partial<ProjectView> = {}): ProjectView {
  return minimalProject({
    tracks: [sampleTrack({ id: "host", range_media_seal: "s" })],
    clips: { tracks: { host: clips }, clip_count: clips.length },
    edit_boundaries: editBoundaries(clips).map((boundary) =>
      boundary.id === "eb:a:b"
        ? { ...boundary, cutaway_word_ids: [cutaway("host", null)] }
        : boundary,
    ),
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          start: 1,
          end: 8,
          text: "one two three",
          words: [
            { text: "one", start: 1, end: 2, word_index: 0 },
            { text: "two", start: 2.5, end: 3.5, word_index: 1 },
            { text: "three", start: 7, end: 8, word_index: 2 },
          ],
        },
      ],
    },
    ...overrides,
  });
}

const words = (start: number, end: number): Selection => ({
  kind: "transcriptRange",
  trackId: "host",
  startWordIndex: start,
  endWordIndex: end,
});
const ctx = {
  role: "host",
  clipboardHasAudio: false,
  tappedWord: false,
  canApply: true,
} as const;

describe("selectionKind", () => {
  const range = makeRangeTarget(project(), [{ start: 1, end: 2 }], ["host"]);
  if (!range) throw new Error("fixture range");
  const cases: [Selection, string][] = [
    [null, "playhead"],
    [words(0, 1), "words"],
    [{ kind: "range", target: range }, "range"],
    [{ kind: "clip", id: "a", trackId: "host" }, "clip"],
    [{ kind: "seam", id: "eb:a:b", trackId: "host" }, "seam"],
    [{ kind: "appliedMute", id: "m1", trackId: "host" }, "appliedMute"],
    [{ kind: "pending", id: "pending-1", trackId: "host" }, "suggestion"],
    [{ kind: "chapter", id: "ch", time: 5 }, "chapter"],
    [{ kind: "social", id: "s" }, "social"],
    [{ kind: "comment", id: "c1" }, "comment"],
    [{ kind: "track", trackId: "host" }, "track"],
    [{ kind: "envelope", trackId: "host" }, "envelope"],
    [{ kind: "envelopePoint", trackId: "host", pointId: "p" }, "envelopePoint"],
    [
      {
        kind: "bleedAttenuation",
        id: "b",
        trackId: "host",
        regionKey: null,
      },
      "bleed",
    ],
  ];
  it.each(cases)("%j is %s", (selection, kind) => {
    expect(selectionKind(selection)).toBe(kind);
  });
});

describe("selectionSpan", () => {
  const withObjects = project({
    applied_edits: {
      count: 1,
      records: [appliedEditRecord({ track_ids: ["host"] })],
    },
    pending_edits: [
      pendingEditView({ id: "p", track_id: "host", track_ids: ["host"] }),
    ],
    comments: [sampleComment()],
  });
  const range = makeRangeTarget(
    withObjects,
    [
      { start: 1, end: 2 },
      { start: 3, end: 5 },
    ],
    ["host"],
  );
  if (!range) throw new Error("fixture range");
  const cases: [string, Selection, unknown][] = [
    ["words", words(0, 1), { start: 1, end: 3.5, trackIds: ["host"] }],
    [
      "range",
      { kind: "range", target: range },
      { start: 1, end: 5, trackIds: ["host"] },
    ],
    [
      "clips",
      { kind: "clip", id: "a", trackId: "host", ids: ["a", "b"] },
      { start: 0, end: 10, trackIds: ["host"] },
    ],
    [
      "seam",
      { kind: "seam", id: "eb:a:b", trackId: "host" },
      { start: 4, end: 4, trackIds: ["host"] },
    ],
    [
      "appliedMute",
      { kind: "appliedMute", id: "edit-1", trackId: "host" },
      { start: 2, end: 3, trackIds: ["host"] },
    ],
    [
      "suggestion",
      { kind: "pending", id: "p", trackId: "host" },
      { start: 2, end: 3, trackIds: ["host"] },
    ],
    [
      "chapter",
      { kind: "chapter", id: "ch", time: 12 },
      { start: 12, end: 12, trackIds: [] },
    ],
    [
      "comment",
      { kind: "comment", id: "c1" },
      { start: 12.5, end: 12.5, trackIds: [] },
    ],
    ["track", { kind: "track", trackId: "host" }, null],
    ["playhead", null, null],
  ];
  it.each(cases)("%s", (_name, selection, expected) => {
    expect(selectionSpan(selection, withObjects)).toEqual(expected);
  });
});

describe("editFacts", () => {
  const base: EditFacts = {
    kind: "playhead",
    count: 0,
    span: null,
    holdsCut: false,
    keep: null,
    hasGap: false,
    suggestedAction: null,
    pendingOffersCut: false,
    pendingCutsAudio: false,
    exactRange: false,
    pendingSplit: false,
    commentResolved: false,
    socialApproved: false,
    shotUnreviewed: false,
    clipboardHasAudio: false,
    tappedWord: false,
    role: "host",
  };

  it("finds the gap between two clips in a range", () => {
    const p = project();
    const across = makeRangeTarget(p, [{ start: 4.5, end: 5.5 }], ["host"]);
    const inside = makeRangeTarget(p, [{ start: 1, end: 2 }], ["host"]);
    if (!across || !inside) throw new Error("fixture range");
    expect(editFacts({ kind: "range", target: across }, p, ctx)).toMatchObject({
      kind: "range",
      hasGap: true,
    });
    expect(editFacts({ kind: "range", target: inside }, p, ctx).hasGap).toBe(
      false,
    );
  });

  it("counts a clip selection", () => {
    expect(
      editFacts(
        { kind: "clip", id: "a", trackId: "host", ids: ["a", "b", "c"] },
        project(),
        ctx,
      ),
    ).toMatchObject({ kind: "clip", count: 3 });
  });

  describe("holdsCut", () => {
    const removal = (overrides = {}) =>
      appliedEditRecord({
        id: "cut-1",
        track_ids: ["host"],
        source_start: 4,
        source_end: 6,
        timeline_start: 4,
        timeline_end: 4,
        restore: { state: "ready" },
        ...overrides,
      });
    const offset = (
      records: ReturnType<typeof appliedEditRecord>[] = [removal()],
      wordOverrides: Record<string, unknown> = {},
    ) =>
      project({
        transcript: {
          utterances: [
            {
              track_id: "host",
              speaker: "Host",
              start: 1,
              end: 8,
              text: "one two three",
              words: [
                { text: "one", start: 1, end: 2, word_index: 0 },
                {
                  text: "two",
                  start: 2.5,
                  end: 3.5,
                  word_index: 1,
                  ...wordOverrides,
                },
                { text: "three", start: 7, end: 8, word_index: 2 },
              ],
            },
          ],
        },
        applied_edits: { count: records.length, records },
      });

    it("tells words across a cut join from the same words with none", () => {
      expect(editFacts(words(1, 2), offset(), ctx)).toMatchObject({
        kind: "words",
        count: 2,
        holdsCut: true,
      });
      expect(editFacts(words(0, 2), offset(), ctx).holdsCut).toBe(true);
      expect(editFacts(words(1, 2), project(), ctx).holdsCut).toBe(false);
    });

    it("is false for words on one side of the join", () => {
      expect(editFacts(words(0, 1), offset(), ctx).holdsCut).toBe(false);
      expect(editFacts(words(2, 2), offset(), ctx).holdsCut).toBe(false);
    });

    it("is false for a cut between two words that were moved apart", () => {
      const moved = structuredClone(offset());
      const [one, two, three] = moved.transcript!.utterances[0]!.words!;
      Object.assign(one!, { timeline_start: 1, timeline_end: 2 });
      Object.assign(two!, { timeline_start: 7, timeline_end: 8 });
      Object.assign(three!, { timeline_start: 2.5, timeline_end: 3.5 });
      expect(editFacts(words(0, 1), moved, ctx).holdsCut).toBe(false);
      expect(editFacts(words(0, 2), moved, ctx).holdsCut).toBe(true);
    });

    it("is false for a join with no record on file", () => {
      expect(editFacts(words(1, 2), offset([]), ctx).holdsCut).toBe(false);
    });

    it("is false for words that are only muted", () => {
      const muted = offset([], { suppressed: true });
      expect(editFacts(words(1, 1), muted, ctx).holdsCut).toBe(false);
      expect(editFacts(words(0, 1), muted, ctx).holdsCut).toBe(false);
    });

    it("is false for ignored words", () => {
      const ignored = offset([], { ignored: true });
      expect(editFacts(words(0, 1), ignored, ctx).holdsCut).toBe(false);
    });

    it("offers a disabled Keep with the History reason when the cut can only be undone there", () => {
      const historyOnly = offset([
        removal({ restore: { state: "history_only" } }),
      ]);
      const host = editFacts(words(1, 2), historyOnly, ctx);
      expect(host.holdsCut).toBe(true);
      expect(host.keep).toEqual({ disabled: UNDO_IN_HISTORY });
      const guest = editFacts(words(1, 2), historyOnly, {
        ...ctx,
        role: "editor",
      });
      expect(guest.keep).toEqual({ disabled: GUEST_HISTORY_ONLY });
    });

    it("offers a ready cut as a restore", () => {
      expect(editFacts(words(1, 2), offset(), ctx).keep).toBe("restore");
      expect(editFacts(words(2, 2), offset(), ctx).keep).toBeNull();
    });

    it("has no Keep for a pause cut that holds no words", () => {
      const pause = project({
        edit_boundaries: editBoundaries(clips),
        applied_edits: { count: 1, records: [removal()] },
      });
      const facts = editFacts(words(1, 2), pause, ctx);
      expect(facts.holdsCut).toBe(false);
      expect(facts.keep).toBeNull();
    });

    it("has no Keep when the cut words belong to another source or track", () => {
      const other = (trackId: string, sourceId: string | null) =>
        project({
          edit_boundaries: editBoundaries(clips).map((boundary) =>
            boundary.id === "eb:a:b"
              ? {
                  ...boundary,
                  cutaway_word_ids: [cutaway(trackId, sourceId)],
                }
              : boundary,
          ),
          applied_edits: { count: 1, records: [removal()] },
        });
      expect(editFacts(words(1, 2), other("host", "src-2"), ctx).holdsCut).toBe(
        false,
      );
      expect(editFacts(words(1, 2), other("guest", null), ctx).holdsCut).toBe(
        false,
      );
      expect(editFacts(words(1, 2), other("host", null), ctx).holdsCut).toBe(
        true,
      );
    });

    it("has no Keep for a link that cannot apply edits, even as an editor", () => {
      const facts = editFacts(words(1, 2), offset(), {
        ...ctx,
        role: "editor",
        canApply: false,
      });
      expect(facts.holdsCut).toBe(false);
      expect(facts.keep).toBeNull();
    });

    it("gives the record's message for an editor link when another cut blocks the restore", () => {
      const blocked = offset([
        removal({
          restore: {
            state: "blocked",
            code: "later_edit",
            message: "Restore the later cut first.",
            blocked_by: ["later"],
          },
        }),
      ]);
      expect(
        editFacts(words(1, 2), blocked, { ...ctx, role: "editor" }).keep,
      ).toEqual({ disabled: "Restore the later cut first." });
    });

    it("is true for an editor link and false for a read-only link", () => {
      expect(
        editFacts(words(1, 2), offset(), { ...ctx, role: "editor" }).holdsCut,
      ).toBe(true);
      expect(
        editFacts(words(1, 2), offset(), { ...ctx, role: "readOnly" }).holdsCut,
      ).toBe(false);
    });

    it("is false for live words", () => {
      expect(editFacts(words(2, 2), offset(), ctx).holdsCut).toBe(false);
      expect(editFacts(words(0, 0), offset(), ctx).holdsCut).toBe(false);
    });

    it("ignores a mute that overlaps live words", () => {
      const muted = offset([
        appliedEditRecord({
          track_ids: ["host"],
          operation: "edit_selected_range",
          params: { action: "mute" },
          timeline_start: 0,
          timeline_end: 100,
        }),
      ]);
      expect(editFacts(words(0, 0), muted, ctx).holdsCut).toBe(false);
    });

    it("counts a removal under a range and not a trim or a mute", () => {
      const removal = appliedEditRecord({ track_ids: ["host"] });
      const trim = appliedEditRecord({
        id: "trim",
        track_ids: ["host"],
        operation: "trim_clip_edge",
      });
      const mute = appliedEditRecord({
        id: "mute",
        track_ids: ["host"],
        params: { mute: true },
      });
      const holds = (records: ReturnType<typeof appliedEditRecord>[]) => {
        const p = project({
          applied_edits: { count: records.length, records },
        });
        const target = makeRangeTarget(p, [{ start: 1.5, end: 3.5 }], ["host"]);
        if (!target) throw new Error("fixture range");
        return editFacts({ kind: "range", target }, p, ctx).holdsCut;
      };
      expect(holds([removal])).toBe(true);
      expect(holds([trim, mute])).toBe(false);
    });

    it("is true at a cut seam and false at a split", () => {
      const left = clipRow({
        id: "l",
        track_id: "host",
        source_end: 4,
        timeline_end: 4,
      });
      const right = clipRow({
        id: "r",
        track_id: "host",
        source_start: 4,
        source_end: 8,
        timeline_start: 4,
        timeline_end: 8,
      });
      const split = project({
        clips: { tracks: { host: [left, right] }, clip_count: 2 },
        edit_boundaries: editBoundaries([left, right]),
      });
      expect(
        editFacts(
          { kind: "seam", id: "eb:a:b", trackId: "host" },
          project(),
          ctx,
        ).holdsCut,
      ).toBe(true);
      expect(
        editFacts({ kind: "seam", id: "eb:l:r", trackId: "host" }, split, ctx),
      ).toMatchObject({ kind: "seam", holdsCut: false });
    });
  });

  it("carries the suggested action and the comment state", () => {
    const p = project({
      pending_edits: [
        pendingEditView({
          id: "p",
          type: "remove",
          suggested_action: "shorten",
        }),
      ],
      comments: [sampleComment({ resolved: true })],
    });
    expect(
      editFacts({ kind: "pending", id: "p", trackId: "host" }, p, ctx)
        .suggestedAction,
    ).toBe("shorten");
    expect(editFacts({ kind: "comment", id: "c1" }, p, ctx)).toMatchObject({
      kind: "comment",
      commentResolved: true,
      suggestedAction: null,
    });
  });

  it("tells an approved social clip from one still proposed", () => {
    const clip = {
      track_id: "host",
      start: 2,
      end: 6,
      score: 0.5,
      title_suggestion: "",
      review_required: false,
    };
    const p = project({
      social_clips: [
        { ...clip, id: "kept", approved: true },
        { ...clip, id: "idea", approved: false },
      ],
    });
    expect(editFacts({ kind: "social", id: "kept" }, p, ctx)).toMatchObject({
      kind: "social",
      socialApproved: true,
    });
    expect(
      editFacts({ kind: "social", id: "idea" }, p, ctx).socialApproved,
    ).toBe(false);
    expect(
      editFacts({ kind: "social", id: "gone" }, p, ctx).socialApproved,
    ).toBe(false);
  });

  it("passes the role and clipboard through", () => {
    expect(
      editFacts(null, project(), {
        role: "readOnly",
        clipboardHasAudio: true,
        tappedWord: false,
        canApply: false,
      }),
    ).toEqual({ ...base, role: "readOnly", clipboardHasAudio: true });
  });
});
