import { describe, expect, it } from "vitest";
import { sampleTrack } from "../../../test/fixtures";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  TrackView,
} from "../../../types/project";
import {
  NO_BOUNDARIES,
  NO_PENDING,
  personOf,
  type ScriptHostModel,
  scriptModelForInputs,
} from "./scriptHostModel";
import { buildScriptBase, type ScriptBase } from "./scriptModel";
import { indexedHasMark } from "./scriptModelIndex";

function makeWords(count: number, startWordIdx: number, startSec: number) {
  return Array.from({ length: count }, (_, i) => ({
    text: i % 5 === 0 ? "um" : i % 2 === 0 ? "Studio" : "episode",
    start: startSec + i * 0.3,
    end: startSec + i * 0.3 + 0.25,
    timeline_start: startSec + i * 0.3,
    timeline_end: startSec + i * 0.3 + 0.25,
    word_index: startWordIdx + i,
    confidence: i === 2 ? 0.45 : 0.98,
    unsure: i === 2,
  }));
}

function makeUtterance(
  id: string,
  trackId: string,
  words: NonNullable<CombinedUtterance["words"]>,
  overrides: Partial<CombinedUtterance> = {},
): CombinedUtterance {
  const first = words[0];
  const last = words[words.length - 1];
  return {
    id,
    track_id: trackId,
    source_id: `src-${trackId}`,
    speaker: `Speaker ${trackId}`,
    mapped: true,
    text: words.map((w) => w.text).join(" "),
    start: first?.start ?? 0,
    end: last?.end ?? 1,
    timeline_start: first?.timeline_start ?? 0,
    timeline_end: last?.timeline_end ?? 1,
    words,
    ...overrides,
  } as CombinedUtterance;
}

function assertBaseParity(actual: ScriptBase, expected: ScriptBase): void {
  expect(actual.turns).toEqual(expected.turns);
  expect(actual.refs).toEqual(expected.refs);
  expect(actual.starts).toEqual(expected.starts);
  expect(actual.lanes).toEqual(expected.lanes);
  for (let i = 0; i < expected.refs.length; i += 1) {
    expect(actual.seekSecOf(i)).toBe(expected.seekSecOf(i));
    expect(actual.timeOf(i)).toEqual(expected.timeOf(i));
    expect(actual.isCut(i)).toBe(expected.isCut(i));
    const ref = expected.refs[i]!;
    if (ref.wordIndex != null) {
      expect(actual.indexOf(ref, "first")).toBe(expected.indexOf(ref, "first"));
      expect(actual.indexOf(ref, "last")).toBe(expected.indexOf(ref, "last"));
    }
  }
}

function assertHostParity(
  actual: ScriptHostModel,
  expected: ScriptHostModel,
): void {
  expect(actual.texts).toEqual(expected.texts);
  expect(actual.silent).toEqual(expected.silent);
  expect(actual.unsure).toEqual(expected.unsure);
  expect(actual.cutAway).toEqual(expected.cutAway);
  expect(actual.hasWords).toBe(expected.hasWords);
  expect(actual.model.turns).toEqual(expected.model.turns);
  expect(actual.model.refs).toEqual(expected.model.refs);
  expect(actual.model.starts).toEqual(expected.model.starts);
}

describe("incremental ScriptBase and ScriptHostModel parity", () => {
  const tracks: TrackView[] = [
    sampleTrack({ id: "t0", speaker: "Host" }),
    sampleTrack({ id: "t1", speaker: "Guest" }),
  ];
  const person = personOf(tracks);

  it("reuses unchanged ScriptTurns across same-count edits while matching cold build", () => {
    const u0 = makeUtterance("u0", "t0", makeWords(4, 0, 0));
    const u1 = makeUtterance("u1", "t1", makeWords(4, 0, 2));
    const u2 = makeUtterance("u2", "t0", makeWords(4, 4, 4));
    const u3 = makeUtterance("u3", "t1", makeWords(4, 4, 6));
    const baseUtterances = [u0, u1, u2, u3];

    const first = buildScriptBase({
      utterances: baseUtterances,
      boundaries: NO_BOUNDARIES,
      person,
    });

    // Edit word text and unsure flag in turn 1 only.
    const editedU1 = makeUtterance(
      "u1",
      "t1",
      (u1.words ?? []).map((w, i) =>
        i === 1 ? { ...w, text: "corrected", unsure: false } : w,
      ),
    );
    const nextUtterances = [u0, editedU1, u2, u3];
    const incremental = buildScriptBase(
      { utterances: nextUtterances, boundaries: NO_BOUNDARIES, person },
      first,
    );
    const cold = buildScriptBase({
      utterances: nextUtterances,
      boundaries: NO_BOUNDARIES,
      person,
    });

    assertBaseParity(incremental, cold);
    expect(incremental.turns[0]).toBe(first.turns[0]);
    expect(incremental.turns[1]).not.toBe(first.turns[1]);
    expect(incremental.turns[2]).toBe(first.turns[2]);
    expect(incremental.turns[3]).toBe(first.turns[3]);
    expect(incremental.lanes.get("t0")).toBe(first.lanes.get("t0"));
  });

  it("shifts downstream indices, updates pauseBefore, and preserves untimed @index keys on word-count changes", () => {
    const u0 = makeUtterance("u0", "t0", makeWords(3, 0, 0));
    const u1 = makeUtterance("u1", "t1", makeWords(4, 0, 2));
    const u2 = makeUtterance("u2", "t0", [], {
      text: "untimed line",
      start: 5,
      end: 6,
      timeline_start: 5,
      timeline_end: 6,
    });
    const u3 = makeUtterance("u3", "t1", makeWords(3, 4, 8));

    const first = buildScriptBase({
      utterances: [u0, u1, u2, u3],
      boundaries: NO_BOUNDARIES,
      person,
    });

    // Cut 2 words from u1 and extend u1 end time so u2's pauseBefore updates.
    const trimmedU1 = makeUtterance("u1", "t1", makeWords(2, 0, 2.5));
    const nextUtterances = [u0, trimmedU1, u2, u3];
    const incremental = buildScriptBase(
      { utterances: nextUtterances, boundaries: NO_BOUNDARIES, person },
      first,
    );
    const cold = buildScriptBase({
      utterances: nextUtterances,
      boundaries: NO_BOUNDARIES,
      person,
    });

    assertBaseParity(incremental, cold);
    expect(incremental.turns[0]).toBe(first.turns[0]);
    // u2 is untimed (@index key) and its index shifted by -2: must match cold exactly.
    expect(incremental.turns[2]!.words[0]!.key).toBe(
      cold.turns[2]!.words[0]!.key,
    );
    expect(incremental.turns[2]!.pauseBefore).toBe(cold.turns[2]!.pauseBefore);
  });

  it("maintains exact parity when cutaway boundaries are added, removed, or drop unmappable words", () => {
    const u0 = makeUtterance("u0", "t0", [
      ...makeWords(3, 0, 0),
      {
        text: "cutout",
        start: 1.0,
        end: 1.4,
        timeline_start: 1.0,
        timeline_end: 1.4,
        word_index: 3,
        mappable: false,
      },
      ...makeWords(2, 4, 1.5),
    ]);
    const u1 = makeUtterance("u1", "t1", makeWords(4, 0, 3));

    const boundary: EditBoundaryView = {
      id: "eb-1",
      track_id: "t0",
      left_clip_id: "c0",
      right_clip_id: "c1",
      timeline_join_sec: 1.0,
      source_gap_sec: 0.4,
      has_cutaway: true,
      cutaway_source_start: 1.0,
      cutaway_source_end: 1.4,
      cutaway_word_ids: [
        {
          track_id: "t0",
          source_id: "src-t0",
          word_index: 3,
          text: "cutout",
          start: 1.0,
          end: 1.4,
        },
      ],
    } as unknown as EditBoundaryView;

    const first = buildScriptBase({
      utterances: [u0, u1],
      boundaries: [],
      person,
    });
    const withBoundary = buildScriptBase(
      { utterances: [u0, u1], boundaries: [boundary], person },
      first,
    );
    const coldWithBoundary = buildScriptBase({
      utterances: [u0, u1],
      boundaries: [boundary],
      person,
    });
    assertBaseParity(withBoundary, coldWithBoundary);
    expect(indexedHasMark(withBoundary.turns, "cut", "eb-1")).toBe(true);

    // Keep (remove boundary): must restore exact parity.
    const removedBoundary = buildScriptBase(
      { utterances: [u0, u1], boundaries: [], person },
      withBoundary,
    );
    assertBaseParity(removedBoundary, first);
    expect(indexedHasMark(removedBoundary.turns, "cut", "eb-1")).toBe(false);
  });

  it("handles duplicate word_index (~2/~3), sparse word_index (>=65536), and suppressed_only rows", () => {
    const u0 = makeUtterance("u0", "t0", [
      { ...makeWords(1, 5, 0)[0]!, word_index: 5, text: "dup" },
      { ...makeWords(1, 70000, 0.5)[0]!, word_index: 70000, text: "far" },
    ]);
    const u1 = makeUtterance("u1", "t1", makeWords(3, 0, 2), {
      suppressed_only: true,
    });
    const u2 = makeUtterance("u2", "t0", [
      { ...makeWords(1, 10, 4)[0]!, word_index: 10, text: "tail" },
    ]);

    const prevHost = scriptModelForInputs({
      utterances: [u0, u1, u2],
      boundaries: NO_BOUNDARIES,
      pending: NO_PENDING,
      tracks,
    });

    // Now edit u2 to introduce a duplicate word_index 5 matching u0.
    const dupU2 = makeUtterance("u2", "t0", [
      { ...makeWords(1, 5, 4)[0]!, word_index: 5, text: "dup2" },
    ]);
    const nextUtterances = [u0, u1, dupU2];
    const nextHost = scriptModelForInputs({
      utterances: nextUtterances,
      boundaries: NO_BOUNDARIES,
      pending: NO_PENDING,
      tracks,
    });
    const coldBase = buildScriptBase({
      utterances: nextUtterances,
      boundaries: NO_BOUNDARIES,
      person,
    });

    expect(nextHost.model.turns).toEqual(coldBase.turns);
    expect(nextHost.model.turns[2]!.words[0]!.key).toBe("t0:src-t0:5~2");
    expect(
      nextHost.model.indexOf(
        { trackId: "t0", sourceId: "src-t0", wordIndex: 5 },
        "first",
      ),
    ).toBe(0);
    expect(
      nextHost.model.indexOf(
        { trackId: "t0", sourceId: "src-t0", wordIndex: 5 },
        "last",
      ),
    ).toBe(5);
    expect(
      nextHost.model.indexOf({
        trackId: "t0",
        sourceId: "src-t0",
        wordIndex: 70000,
      }),
    ).toBe(1);
    expect(nextHost.silent).toEqual(new Set([2, 3, 4]));
    expect(nextHost.unsure).toEqual([]);
    expect(prevHost.silent).toEqual(new Set([2, 3, 4]));
  });

  it("matches cold HostBase across scriptModelForInputs when person changes", () => {
    const u0 = makeUtterance("u0", "t0", makeWords(3, 0, 0), {
      speaker: "",
    });
    const u1 = makeUtterance("u1", "t1", makeWords(3, 0, 2), {
      speaker: "",
    });
    const hostA = scriptModelForInputs({
      utterances: [u0, u1],
      boundaries: NO_BOUNDARIES,
      pending: NO_PENDING,
      tracks,
    });
    const swappedTracks = [tracks[1]!, tracks[0]!];
    const hostB = scriptModelForInputs({
      utterances: [u0, u1],
      boundaries: NO_BOUNDARIES,
      pending: NO_PENDING,
      tracks: swappedTracks,
    });
    const coldB = buildScriptBase({
      utterances: [u0, u1],
      boundaries: NO_BOUNDARIES,
      person: personOf(swappedTracks),
    });
    assertHostParity(hostB, {
      ...hostA,
      model: coldB,
    });
  });

  it("handles NaN/non-finite timestamps and boundaries cleanly across incremental rebuilds", () => {
    const u0 = makeUtterance("u0", "t0", [
      {
        text: "nan-word",
        start: Number.NaN,
        end: Number.NaN,
        timeline_start: undefined,
        timeline_end: undefined,
        word_index: 0,
      },
      ...makeWords(2, 1, 1),
    ]);
    const u1 = makeUtterance("u1", "t1", makeWords(3, 0, 3));
    const nanBoundary: EditBoundaryView = {
      id: "eb-nan",
      track_id: "t0",
      left_clip_id: "c0",
      right_clip_id: "c1",
      timeline_join_sec: Number.NaN,
      source_gap_sec: 0.5,
      has_cutaway: true,
      cutaway_source_start: 0.5,
      cutaway_source_end: 1.0,
      cutaway_word_ids: [
        {
          track_id: "t0",
          source_id: "src-t0",
          word_index: -1,
          text: "uh",
          start: 0.5,
          end: 1.0,
        },
      ],
    } as unknown as EditBoundaryView;

    const first = buildScriptBase({
      utterances: [u0, u1],
      boundaries: [nanBoundary],
      person,
    });
    const editedU1 = makeUtterance(
      "u1",
      "t1",
      (u1.words ?? []).map((w, i) => (i === 0 ? { ...w, text: "edited" } : w)),
    );
    const inc = buildScriptBase(
      { utterances: [u0, editedU1], boundaries: [nanBoundary], person },
      first,
    );
    const cold = buildScriptBase({
      utterances: [u0, editedU1],
      boundaries: [nanBoundary],
      person,
    });
    assertBaseParity(inc, cold);
    expect(inc.turns[0]).toBe(first.turns[0]);
  });

  it("reuses 2,399/2,400 turns and untouched track lanes across 3h / 4-track / 31,200-word / 400-boundary rebuilds", () => {
    const fourTracks = [0, 1, 2, 3].map((i) =>
      sampleTrack({ id: `t${i}`, speaker: `Speaker ${i}` }),
    );
    const fourPerson = personOf(fourTracks);
    const nextIdx = [0, 0, 0, 0];
    const utterances: CombinedUtterance[] = [];
    for (let u = 0; u < 2400; u += 1) {
      const tr = u % 4;
      const trackId = `t${tr}`;
      const words = makeWords(13, nextIdx[tr]!, u * 4.5);
      nextIdx[tr]! += 13;
      utterances.push(makeUtterance(`u-${u}`, trackId, words));
    }
    const boundaries: EditBoundaryView[] = Array.from(
      { length: 400 },
      (_, b) => {
        const tr = b % 4;
        const joinSec = b * 27 + 3;
        return {
          id: `eb-${b}`,
          track_id: `t${tr}`,
          left_clip_id: `cl-${b}`,
          right_clip_id: `cr-${b}`,
          timeline_join_sec: joinSec,
          source_gap_sec: 0.7,
          has_cutaway: true,
          cutaway_source_start: joinSec,
          cutaway_source_end: joinSec + 0.7,
          cutaway_word_ids: [
            {
              track_id: `t${tr}`,
              source_id: `src-t${tr}`,
              word_index: -1 - b,
              text: "um",
              start: joinSec + 0.1,
              end: joinSec + 0.3,
            },
          ],
        } as unknown as EditBoundaryView;
      },
    );
    const pending: PendingEditView[] = [];

    const prevBase = buildScriptBase({
      utterances,
      boundaries,
      person: fourPerson,
    });
    const editedSameCount = utterances.slice();
    const target = editedSameCount[120]!;
    editedSameCount[120] = {
      ...target,
      words: (target.words ?? []).map((w, i) =>
        i === 0 ? { ...w, text: "edited" } : w,
      ),
    };

    const coldSame = buildScriptBase({
      utterances: editedSameCount,
      boundaries,
      person: fourPerson,
    });
    const incSame = buildScriptBase(
      { utterances: editedSameCount, boundaries, person: fourPerson },
      prevBase,
    );
    expect(incSame.turns).toEqual(coldSame.turns);
    let reusedTurns = 0;
    for (let i = 0; i < prevBase.turns.length; i += 1) {
      if (incSame.turns[i] === prevBase.turns[i]) reusedTurns += 1;
    }
    expect(reusedTurns).toBe(2399);
    expect(incSame.lanes.get("t1")).toBe(prevBase.lanes.get("t1"));
    expect(incSame.lanes.get("t2")).toBe(prevBase.lanes.get("t2"));
    expect(incSame.lanes.get("t3")).toBe(prevBase.lanes.get("t3"));

    // Verify scriptModelForInputs reuse across 1 utterance cut + 1 new boundary (Keep/Cut).
    const hostPrev = scriptModelForInputs({
      utterances,
      boundaries,
      pending,
      tracks: fourTracks,
    });
    const cutUtterances = utterances.slice();
    const cutTarget = cutUtterances[100]!;
    cutUtterances[100] = {
      ...cutTarget,
      words: (cutTarget.words ?? []).slice(0, 10),
    };
    const nextBoundaries = [
      ...boundaries,
      {
        id: "eb-new",
        track_id: "t0",
        left_clip_id: "cl-new",
        right_clip_id: "cr-new",
        timeline_join_sec: 452,
        source_gap_sec: 0.7,
        has_cutaway: true,
        cutaway_source_start: 452,
        cutaway_source_end: 452.7,
        cutaway_word_ids: [
          {
            track_id: "t0",
            source_id: "src-t0",
            word_index: 99999,
            text: "um",
            start: 452.1,
            end: 452.3,
          },
        ],
      } as unknown as EditBoundaryView,
    ];
    const hostCut = scriptModelForInputs({
      utterances: cutUtterances,
      boundaries: nextBoundaries,
      pending,
      tracks: fourTracks,
    });
    const coldCut = buildScriptBase({
      utterances: cutUtterances,
      boundaries: nextBoundaries,
      person: fourPerson,
    });
    expect(hostCut.model.turns).toEqual(coldCut.turns);
    for (let i = 0; i < 100; i += 1) {
      expect(hostCut.model.turns[i]).toBe(hostPrev.model.turns[i]);
    }
  });

  it("rebuilds track lane when a trailing turn on a shared track is deleted", () => {
    const u0 = makeUtterance("u0", "t0", makeWords(2, 0, 10));
    const u1 = makeUtterance("u1", "t1", makeWords(2, 10, 20));
    const u2 = makeUtterance("u2", "t0", makeWords(2, 20, 30));
    const pending: PendingEditView[] = [
      {
        id: "pe-1",
        track_id: "t0",
        source_id: "src-t0",
        start: 10.05,
        end: 10.2,
        text: "um",
        reason: "filler",
      } as unknown as PendingEditView,
      {
        id: "pe-tail",
        track_id: "t0",
        source_id: "src-t0",
        start: 30.0,
        end: 30.25,
        text: "um",
        reason: "filler",
      } as unknown as PendingEditView,
    ];

    const baseFirst = buildScriptBase({
      utterances: [u0, u1, u2],
      boundaries: NO_BOUNDARIES,
      person,
    });
    const baseShrunk = buildScriptBase(
      { utterances: [u0, u1], boundaries: NO_BOUNDARIES, person },
      baseFirst,
    );
    assertBaseParity(
      baseShrunk,
      buildScriptBase({
        utterances: [u0, u1],
        boundaries: NO_BOUNDARIES,
        person,
      }),
    );
    expect(baseShrunk.lanes.get("t0")?.every((w) => w.turn < 2)).toBe(true);

    // Verify scriptModelForInputs attaches pending suggestions without crashing after u2 deletion.
    const hostFirst = scriptModelForInputs({
      utterances: [u0, u1, u2],
      boundaries: NO_BOUNDARIES,
      pending,
      tracks,
    });
    expect(hostFirst.model.turns).toHaveLength(3);
    const hostShrunk = scriptModelForInputs({
      utterances: [u0, u1],
      boundaries: NO_BOUNDARIES,
      pending,
      tracks,
    });
    expect(hostShrunk.model.turns).toHaveLength(2);
  });

  it("replaces cutaway boundary placements accurately when turns reorder", () => {
    const u0 = makeUtterance("u0", "t0", makeWords(3, 0, 10));
    const u1 = makeUtterance("u1", "t1", makeWords(3, 10, 20));
    const boundary = {
      id: "eb-reorder",
      track_id: "t0",
      left_clip_id: "c1",
      right_clip_id: "c2",
      timeline_join_sec: 10.4,
      source_gap_sec: 0.5,
      has_cutaway: true,
      cutaway_source_start: 10.4,
      cutaway_source_end: 10.9,
      cutaway_word_ids: [
        {
          track_id: "t0",
          source_id: "src-t0",
          word_index: 901,
          text: "uh",
          start: 10.45,
          end: 10.65,
        },
      ],
    } as unknown as EditBoundaryView;

    const initial = buildScriptBase({
      utterances: [u0, u1],
      boundaries: [boundary],
      person,
    });
    assertBaseParity(
      buildScriptBase(
        { utterances: [u1, u0], boundaries: [boundary], person },
        initial,
      ),
      buildScriptBase({
        utterances: [u1, u0],
        boundaries: [boundary],
        person,
      }),
    );
  });

  it("maintains exact ~2 repeat keys and turn ids across intra-turn, cross-turn, delete, edit, head-insert, and shift transitions", () => {
    const checkParity = (
      utts: CombinedUtterance[],
      prev: ScriptBase | undefined,
    ): ScriptBase => {
      const inc = buildScriptBase(
        { utterances: utts, boundaries: NO_BOUNDARIES, person },
        prev,
      );
      assertBaseParity(
        inc,
        buildScriptBase({
          utterances: utts,
          boundaries: NO_BOUNDARIES,
          person,
        }),
      );
      return inc;
    };

    const uA = makeUtterance("uA", "t0", makeWords(2, 0, 10));
    const uMid = makeUtterance("uMid", "t1", makeWords(1, 5, 15));
    const uB = makeUtterance("uB", "t0", makeWords(2, 10, 20));
    const base0 = checkParity([uA, uMid, uB], undefined);

    // 2a: Intra-dirty-chunk repeat ([0, 0]) while earlier chunk is reused.
    const uBIntra = makeUtterance("uB", "t0", [
      ...makeWords(1, 20, 20),
      ...makeWords(1, 20, 21),
    ]);
    const baseIntra = checkParity([uA, uMid, uBIntra], base0);
    expect(baseIntra.turns[2]?.words[1]?.key).toContain("~2");

    // 2b: Two dirty chunks colliding on word_index=30 across a separating turn.
    const uADirty = makeUtterance("uA", "t0", makeWords(1, 30, 10));
    const uBDirty = makeUtterance("uB", "t0", makeWords(1, 30, 20));
    const baseCross = checkParity([uADirty, uMid, uBDirty], baseIntra);
    expect(baseCross.turns[2]?.words[0]?.key).toContain("~2");
    expect(baseCross.turns[2]?.id).toContain("~2");

    // 2d: Text edit on the ~2 turn preserves ~2 word key and turn.id.
    const uBEditedText = makeUtterance("uB", "t0", [
      { ...uBDirty.words![0]!, text: "changed" },
    ]);
    const baseTextEdit = checkParity([uADirty, uMid, uBEditedText], baseCross);
    expect(baseTextEdit.turns[2]?.words[0]?.key).toBe(
      baseCross.turns[2]?.words[0]?.key,
    );
    expect(baseTextEdit.turns[2]?.id).toBe(baseCross.turns[2]?.id);

    // 2c: Deleting the earlier repeating turn drops ~2 from the surviving turn.
    const baseAfterDelete = checkParity([uMid, uBEditedText], baseTextEdit);
    expect(baseAfterDelete.turns[1]?.words[0]?.key).not.toContain("~");

    // 2e: Inserting a duplicate turn at index 0 triggers ~2 on the surviving turn.
    const uHeadDup = makeUtterance("uHead", "t0", makeWords(1, 30, 5));
    const baseHeadInsert = checkParity(
      [uHeadDup, uMid, uBEditedText],
      baseAfterDelete,
    );
    expect(baseHeadInsert.turns[2]?.words[0]?.key).toContain("~2");

    // R2-1: Rebuilt turn colliding with a shiftChunk-ed turn (pauseBefore changed).
    const s0 = makeUtterance("s0", "t0", makeWords(1, 5, 1.0), {
      speaker: "Host",
    });
    const s1 = makeUtterance("s1", "t0", makeWords(1, 10, 2.0), {
      speaker: "Guest",
    });
    const baseShiftPrev = checkParity([s0, s1], undefined);
    const s0Overlap = makeUtterance(
      "s0",
      "t0",
      [{ ...s0.words![0]!, word_index: 10, end: 1.5, timeline_end: 1.5 }],
      { speaker: "Host" },
    );
    const baseShiftInc = checkParity([s0Overlap, s1], baseShiftPrev);
    expect(baseShiftInc.turns[1]?.words[0]?.key).toContain("~2");
    expect(baseShiftInc.turns[1]?.id).toContain("~2");

    // Swap two repeating turns that share the same indexedSequence.
    const sw0 = makeUtterance("sw0", "t0", makeWords(1, 5, 1.0));
    const swMid = makeUtterance("swMid", "t1", makeWords(1, 0, 2.0));
    const sw2 = makeUtterance("sw2", "t0", makeWords(1, 5, 3.0));
    const baseSwap0 = checkParity([sw0, swMid, sw2], undefined);
    const baseSwapped = checkParity([sw2, swMid, sw0], baseSwap0);
    expect(baseSwapped.turns[0]?.words[0]?.key).not.toContain("~");
    expect(baseSwapped.turns[2]?.words[0]?.key).toContain("~2");
  });

  it("refreshes per-boundary cutaway previews when keptEdgeKeys changes without changing shownAtJoin", () => {
    const wEdge = {
      track_id: "t0",
      source_id: "src-t0",
      word_index: 1,
      text: "edge",
      start: 9.8,
      end: 10.2,
    };
    const wInside = {
      track_id: "t0",
      source_id: "src-t0",
      word_index: 2,
      text: "inside",
      start: 10.3,
      end: 10.6,
    };
    const boundaries = [
      {
        id: "b1",
        track_id: "t0",
        left_clip_id: "c1",
        right_clip_id: "c2",
        timeline_join_sec: 10,
        source_gap_sec: 0.7,
        has_cutaway: true,
        cutaway_source_start: 10.0,
        cutaway_source_end: 10.7,
        cutaway_word_ids: [wEdge, wInside],
      },
      {
        id: "b2",
        track_id: "t0",
        left_clip_id: "c2",
        right_clip_id: "c3",
        timeline_join_sec: 20,
        source_gap_sec: 0.4,
        has_cutaway: true,
        cutaway_source_start: 20.0,
        cutaway_source_end: 20.4,
        cutaway_word_ids: [{ ...wEdge, start: 20.1, end: 20.3 }],
      },
    ] as unknown as EditBoundaryView[];
    const u0 = makeUtterance("u0", "t0", makeWords(2, 50, 5));
    const u1Kept = makeUtterance("u1", "t1", [
      {
        text: "edge",
        start: 9.8,
        end: 10.2,
        timeline_start: 9.8,
        timeline_end: 10.2,
        word_index: 1,
        confidence: 0.98,
        unsure: false,
        timing_target: { track_id: "t0", source_id: "src-t0", word_index: 1 },
      } as NonNullable<CombinedUtterance["words"]>[number],
    ]);
    const u1Changed = makeUtterance("u1", "t1", [
      { ...u1Kept.words![0]!, text: "changed" },
    ]);

    const prev = buildScriptBase({
      utterances: [u0, u1Kept],
      boundaries,
      person,
    });
    const nextInc = buildScriptBase(
      { utterances: [u0, u1Changed], boundaries, person },
      prev,
    );
    const nextCold = buildScriptBase({
      utterances: [u0, u1Changed],
      boundaries,
      person,
    });
    expect(nextInc.turns).toEqual(nextCold.turns);
  });
});
