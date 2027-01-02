import { describe, expect, it } from "vitest";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type {
  ClipRow,
  CombinedUtterance,
  ProjectView,
  TranscriptWordView,
} from "../types/project";
import {
  overlayTranscriptWords,
  utteranceSourceKey,
} from "./overlayTranscriptWords";
import { projectFromDocumentSnapshot } from "./projectPatch";
import { sameItems } from "./reuseUnchanged";
import {
  sameEdgeSuppressedWords,
  sameIgnoredWords,
  sameLockedWords,
  sameRowHeader,
  sameSuppressedOnly,
} from "./transcriptRowHeader";

function word(
  text: string,
  start: number,
  end: number,
  extra: Partial<TranscriptWordView> = {},
): TranscriptWordView {
  return {
    text,
    word_index: 0,
    start,
    end,
    timeline_start: start,
    timeline_end: end,
    mappable: true,
    ...extra,
  };
}

function row(
  trackId: string,
  start: number,
  end: number,
  text: string,
  extra: Partial<CombinedUtterance> = {},
): CombinedUtterance {
  return {
    track_id: trackId,
    source_id: null,
    speaker: `Speaker ${trackId}`,
    start,
    end,
    text,
    timeline_start: start,
    timeline_end: end,
    mappable: true,
    words: [word(text, start, end)],
    ...extra,
  };
}

function shellOf(project: ProjectView): ProjectView {
  const shell = structuredClone(project);
  for (const u of shell.transcript?.utterances ?? []) {
    delete u.words;
  }
  shell.meta.hydration = { transcript_words: false, history_groups: false };
  return shell;
}

describe("overlayTranscriptWords edge cases and parity", () => {
  it("handles duplicate source keys, mixed hydrated rows, NaN bounds, and undefined-vs-empty lists", () => {
    const prevRows: CombinedUtterance[] = [
      row("t0", 0, 1, "no-words-prev", { words: undefined }),
      row("t0", 1, 2, "dup", {
        words: [word("dup-first", 1, 2)],
        ignored_word_indices: [],
      }),
      row("t0", 1, 2, "dup", {
        words: [word("dup-second", 1, 2)],
      }),
      row("t1", Number.NaN, Number.NaN, "nan-times", {
        timeline_start: 10,
        timeline_end: 11,
        words: [word("nan-times", 10, 11)],
      }),
      row("t0", 3, 4, "shifted", {
        timeline_spans: [{ start: 3, end: 4 }],
        words: [word("shifted", 3, 4)],
      }),
    ];

    const clips: Record<string, ClipRow[]> = {
      t0: [
        clipRow({
          id: "c0",
          track_id: "t0",
          source_start: 0,
          source_end: 10,
          timeline_start: 0,
          timeline_end: 10,
        }),
      ],
      t1: [
        clipRow({
          id: "c1",
          track_id: "t1",
          source_start: 0,
          source_end: 15,
          timeline_start: 0,
          timeline_end: 15,
        }),
      ],
    };

    const prev = minimalProject({
      tracks: [sampleTrack({ id: "t0" }), sampleTrack({ id: "t1" })],
      clips: { clip_count: 2, tracks: clips },
      transcript: { utterances: prevRows },
      meta: {
        name: "Test",
        workspace_dir: "/tmp",
        hydration: { transcript_words: true, history_groups: true },
      },
    });

    // Build an incoming shell snapshot with:
    // - first row hydrated directly (should not consume from prev queue)
    // - duplicate keys consumed FIFO
    // - NaN start/end row matched
    // - shifted t0 clips (+2s) reflected in shifted utterance + timeline_spans
    // - undefined ignored_word_indices matching [] on prev
    const incoming = shellOf(prev);
    incoming.clips.tracks.t0 = [
      clipRow({
        id: "c0",
        track_id: "t0",
        source_start: 0,
        source_end: 10,
        timeline_start: 2,
        timeline_end: 12,
      }),
    ];
    incoming.transcript = {
      utterances: [
        row("t0", 1, 2, "dup", { words: [word("fresh-inline", 1, 2)] }),
        {
          ...row("t0", 1, 2, "dup", {
            timeline_start: 3,
            timeline_end: 4,
            words: undefined,
          }),
        },
        {
          ...row("t0", 1, 2, "dup", {
            timeline_start: 3,
            timeline_end: 4,
            words: undefined,
          }),
        },
        {
          ...row("t1", Number.NaN, Number.NaN, "nan-times", {
            timeline_start: 10,
            timeline_end: 11,
            words: undefined,
          }),
        },
        {
          ...row("t0", 3, 4, "shifted", {
            timeline_start: 5,
            timeline_end: 6,
            timeline_spans: [{ start: 5, end: 6 }],
            words: undefined,
          }),
        },
      ],
    };

    const next = projectFromDocumentSnapshot(prev, { project: incoming });
    const out = next?.transcript?.utterances ?? [];
    expect(out).toHaveLength(5);
    expect(out[0]?.words?.[0]?.text).toBe("fresh-inline");
    expect(out[1]?.words?.[0]?.text).toBe("dup-first");
    expect(out[1]?.words?.[0]?.timeline_start).toBe(3);
    expect(out[2]?.words?.[0]?.text).toBe("dup-second");
    expect(out[2]?.words?.[0]?.timeline_start).toBe(3);
    expect(out[3]?.words?.[0]?.text).toBe("nan-times");
    expect(out[4]?.words?.[0]?.text).toBe("shifted");
    expect(out[4]?.words?.[0]?.timeline_start).toBe(5);
    expect(next?.meta.hydration?.transcript_words).toBe(true);
  });

  it("consumes QueueBucket entries sharing start time with distinct end times out of order", () => {
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "t0" })],
      transcript: {
        utterances: [
          row("t0", 1, 2, "a", { words: [word("a", 1, 2)] }),
          row("t0", 1, 3, "b", { words: [word("b", 1, 3)] }),
          row("t0", 1, 4, "c", { words: [word("c", 1, 4)] }),
        ],
      },
      meta: {
        name: "Test",
        workspace_dir: "/tmp",
        hydration: { transcript_words: true, history_groups: true },
      },
    });
    // Reorder 3 shared-start rows [b, c, a] so non-head consumption leaves undefined slots.
    const reordered = shellOf(prev);
    const [uA, uB, uC] = reordered.transcript!.utterances;
    reordered.transcript!.utterances = [uB!, uC!, uA!];
    const next = projectFromDocumentSnapshot(prev, { project: reordered });
    const out = next?.transcript?.utterances ?? [];
    expect(out[0]?.words?.[0]?.text).toBe("b");
    expect(out[1]?.words?.[0]?.text).toBe("c");
    expect(out[2]?.words?.[0]?.text).toBe("a");
    expect(next?.meta.hydration?.transcript_words).toBe(true);

    // Duplicate/missing lookup after non-head consumption must not crash on undefined slot.
    const dupMissing = shellOf(prev);
    dupMissing.transcript!.utterances = [
      uB!,
      row("t0", 1, 3, "b", { words: undefined }),
    ];
    const afterMissing = projectFromDocumentSnapshot(prev, {
      project: dupMissing,
    });
    const outMissing = afterMissing?.transcript?.utterances ?? [];
    expect(outMissing[0]?.words?.[0]?.text).toBe("b");
    expect(outMissing[1]?.words).toBeUndefined();
    expect(afterMissing?.meta.hydration?.transcript_words).toBe(false);
  });

  it("detects origin_track_id, source_id, and timing.steps clip mapping changes", () => {
    const u0 = row("t0", 0, 2, "hello", { source_id: "src-shared" });
    const prev = minimalProject({
      tracks: [sampleTrack({ id: "t0" }), sampleTrack({ id: "t1" })],
      clips: {
        clip_count: 1,
        tracks: {
          t1: [
            clipRow({
              id: "c1",
              track_id: "t1",
              origin_track_id: "t0",
              source_id: "src-shared",
              source_start: 0,
              source_end: 5,
              timeline_start: 0,
              timeline_end: 5,
              timing: {
                method: "anchor",
                micro_fade_ms: 4,
                steps: [{ at: 1, delta_sec: 0.01 }],
              },
            }),
          ],
        },
      },
      transcript: { utterances: [u0] },
      meta: {
        name: "Test",
        workspace_dir: "/tmp",
        hydration: { transcript_words: true, history_groups: true },
      },
    });

    const identicalShell = shellOf(prev);
    const sameOut = overlayTranscriptWords(
      prev.transcript,
      identicalShell.transcript,
      prev,
      identicalShell,
    );
    expect(sameOut.complete).toBe(true);
    expect(sameOut.transcript?.utterances).toBe(prev.transcript?.utterances);

    // Mutate timing.steps on the clip sitting on t1 with origin_track_id: "t0".
    const changedShell = shellOf(prev);
    changedShell.clips.tracks.t1![0]!.timing = {
      method: "anchor",
      micro_fade_ms: 4,
      steps: [{ at: 1, delta_sec: 0.05 }],
    };
    const changedOut = overlayTranscriptWords(
      prev.transcript,
      changedShell.transcript,
      prev,
      changedShell,
    );
    expect(changedOut.complete).toBe(false);
    expect(changedOut.transcript?.utterances[0]?.words).toBeUndefined();
  });

  it("matches sameRowHeader and list helpers across missing/undefined/non-enumerable keys", () => {
    const a = row("t0", 0, 1, "a", { ignored_word_indices: [1, 2] });
    const b = { ...a, words: [word("changed", 0, 1)] };
    expect(sameRowHeader(a, b)).toBe(true);

    const withExtraUndef = {
      ...a,
      custom_extra: undefined,
    } as CombinedUtterance;
    expect(sameRowHeader(a, withExtraUndef)).toBe(false);
    expect(sameRowHeader(withExtraUndef, a)).toBe(false);

    const nonEnumWords = { ...a };
    Object.defineProperty(nonEnumWords, "words", {
      value: a.words,
      enumerable: false,
    });
    expect(sameRowHeader(a, nonEnumWords)).toBe(true);
    expect(sameRowHeader(nonEnumWords, a)).toBe(true);

    const protoToString = Object.getOwnPropertyDescriptor(
      Object.prototype,
      "toString",
    )?.value as unknown;
    const withProtoOwn = {
      ...a,
      toString: protoToString,
    } as CombinedUtterance;
    expect(sameRowHeader(withProtoOwn, a)).toBe(false);
    expect(sameRowHeader(a, withProtoOwn)).toBe(false);

    expect(
      sameIgnoredWords(
        row("t0", 0, 1, "a"),
        row("t0", 0, 1, "a", { ignored_word_indices: [] }),
      ),
    ).toBe(true);
    expect(
      sameEdgeSuppressedWords(a, { ...a, edge_suppressed_word_indices: [0] }),
    ).toBe(false);
    expect(sameLockedWords(a, { ...a, locked_word_indices: [1] })).toBe(false);
    expect(sameSuppressedOnly(a, { ...a, suppressed_only: true })).toBe(false);
    expect(utteranceSourceKey(a)).toBe("t0\u0000\u00000\u00001");
  });

  it("preserves exact identity and hydration parity on 3-hour scale (15,000 utterances, 3,600 clips)", () => {
    const TRACKS = 4;
    const CLIPS_PER_TRACK = 900;
    const UTTERANCES = 15000;
    const tracks = Array.from({ length: TRACKS }, (_, t) =>
      sampleTrack({ id: `t${t}`, speaker: `Speaker ${t}` }),
    );
    const clipsByTrack: Record<string, ClipRow[]> = {};
    for (let t = 0; t < TRACKS; t++) {
      clipsByTrack[`t${t}`] = Array.from({ length: CLIPS_PER_TRACK }, (_, c) =>
        clipRow({
          id: `c-${t}-${c}`,
          track_id: `t${t}`,
          source_id: `src-${t}`,
          timeline_start: c * 12,
          timeline_end: c * 12 + 11.5,
          source_start: c * 12.5,
          source_end: c * 12.5 + 11.5,
        }),
      );
    }
    const utterances: CombinedUtterance[] = Array.from(
      { length: UTTERANCES },
      (_, u) => {
        const t = u % TRACKS;
        const s = u * 0.72;
        return row(`t${t}`, s, s + 0.5, "word", {
          source_id: `src-${t}`,
        });
      },
    );
    const prev = minimalProject({
      timeline_duration_sec: 10800,
      tracks,
      clips: { clip_count: TRACKS * CLIPS_PER_TRACK, tracks: clipsByTrack },
      transcript: { utterances },
      meta: {
        name: "3h",
        workspace_dir: "/tmp",
        hydration: { transcript_words: true, history_groups: true },
      },
    });
    const shellUtterances = utterances.map(
      ({ words: _w, ...rest }) => rest as CombinedUtterance,
    );
    const shell: ProjectView = {
      ...prev,
      meta: {
        ...prev.meta,
        hydration: { transcript_words: false, history_groups: false },
      },
      transcript: { utterances: shellUtterances },
      clips: {
        ...prev.clips,
        tracks: Object.fromEntries(
          Object.entries(prev.clips.tracks).map(([k, v]) => [
            k,
            v.map((c) => ({ ...c })),
          ]),
        ),
      },
    };

    const out = projectFromDocumentSnapshot(prev, { project: shell });

    expect(out?.transcript?.utterances).toBe(prev.transcript?.utterances);
    expect(out?.meta.hydration?.transcript_words).toBe(true);
    expect(
      sameItems(
        out?.transcript?.utterances ?? [],
        prev.transcript?.utterances ?? [],
      ),
    ).toBe(true);
  });
});
