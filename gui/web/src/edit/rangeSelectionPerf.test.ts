import { describe, expect, it } from "vitest";
import { matchCutOf } from "../stage/edit/script/findCut";
import { scriptModelFor } from "../stage/edit/script/scriptHostModel";
import { findMatches } from "../stages/edit/findMatches";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { scriptUtterance, scriptWord } from "../test/scriptHostKit";
import type {
  ClipRow,
  CombinedUtterance,
  ProjectView,
  TimelineSpan,
} from "../types/project";
import {
  findTranscriptWord,
  findTranscriptWordIn,
  findTranscriptWords,
  trackWordTexts,
  transcriptSpanText,
  transcriptWordRange,
  transcriptWordStretches,
} from "../utils/transcript";
import {
  makeRangeTarget,
  rangeIsCurrent,
  resolveSelectionRange,
  resolveTranscriptLaneTarget,
} from "./rangeSelection";

function referenceFindTranscriptWords(
  project: ProjectView,
  trackId: string,
  lo: number,
  hi: number,
  sourceId?: string | null,
) {
  const found = new Map();
  for (const u of project.transcript?.utterances ?? []) {
    if (
      u.track_id !== trackId ||
      (u.source_id ?? null) !== (sourceId ?? null)
    ) {
      continue;
    }
    for (const w of u.words ?? []) {
      const idx = w.word_index;
      if (idx == null || idx < lo || idx > hi) continue;
      if (!found.has(idx)) found.set(idx, w);
    }
  }
  return found;
}

describe("transcriptWordIndex edge cases and parity", () => {
  it("handles duplicate, out-of-order, float, empty, and NaN queries identically", () => {
    const u1 = scriptUtterance("host", "Host", [
      scriptWord("alpha", 10, 1.0),
      scriptWord("beta", 5, 2.0),
      scriptWord("gamma", 10, 3.0), // duplicate disagreeing text
      scriptWord("half", 2.5, 4.0),
    ]);
    const u2 = scriptUtterance("host", "Host", [scriptWord("other", 5, 5.0)], {
      source_id: "rec-2",
    });
    const u3 = scriptUtterance("guest", "Guest", [
      scriptWord("guestWord", 5, 6.0),
    ]);
    const utterances: CombinedUtterance[] = [u1, u2, u3];
    const p = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      transcript: { utterances },
    });

    expect(findTranscriptWordIn(utterances, "host", 10)?.text).toBe("alpha");
    expect(findTranscriptWordIn(utterances, "host", 5, "rec-2")?.text).toBe(
      "other",
    );
    expect(findTranscriptWord(p, "host", Number.NaN)).toBeNull();
    expect(findTranscriptWord(p, "missing", 5)).toBeNull();

    expect(findTranscriptWords(p, "host", 2, 10)).toEqual(
      referenceFindTranscriptWords(p, "host", 2, 10),
    );
    expect(findTranscriptWords(p, "host", 10, 2).size).toBe(0);
    expect(findTranscriptWords(p, "host", Number.NaN, 10)).toEqual(
      referenceFindTranscriptWords(p, "host", Number.NaN, 10),
    );
    expect(
      findTranscriptWords(
        p,
        "host",
        Number.NEGATIVE_INFINITY,
        Number.POSITIVE_INFINITY,
      ),
    ).toEqual(
      referenceFindTranscriptWords(
        p,
        "host",
        Number.NEGATIVE_INFINITY,
        Number.POSITIVE_INFINITY,
      ),
    );

    expect(transcriptSpanText(p, "host", 10, 10)).toBeNull();
    expect(trackWordTexts(p, "host").get(10)).toBeNull();
    expect(trackWordTexts(p, "host").get(5)).toBe("beta");
    expect(transcriptWordRange(p, "host", 5, 10)?.text).toBe("beta alpha");

    // In-place push invalidates the WeakMap cache.
    utterances.push(
      scriptUtterance("host", "Host", [scriptWord("delta", 20, 7.0)]),
    );
    expect(findTranscriptWordIn(utterances, "host", 20)?.text).toBe("delta");
    expect(transcriptWordStretches(p, "host", 5, 10)).toEqual([
      { start: 1, end: 3.4 },
    ]);
  });
});

describe("rangeSelection WeakMap index mutations and parity", () => {
  it("invalidates on in-place lane mutations and non-finite clip bounds", () => {
    const c1 = clipRow({
      id: "c1",
      track_id: "host",
      source_start: 0,
      source_end: 10,
      timeline_start: 0,
      timeline_end: 10,
      range_seal: "s1",
    });
    const c2 = clipRow({
      id: "c2",
      track_id: "host",
      source_start: 20,
      source_end: 30,
      timeline_start: 20,
      timeline_end: 30,
      range_seal: "s2",
    });
    const p = minimalProject({
      tracks: [sampleTrack({ id: "host", range_media_seal: "m" })],
      clips: {
        clip_count: 2,
        tracks: { host: [c1, c2] },
      },
      transcript: {
        utterances: [
          scriptUtterance("host", "Host", [
            scriptWord("one", 0, 1),
            scriptWord("two", 1, 25),
          ]),
        ],
      },
    });

    const target1 = makeRangeTarget(p, [{ start: 1, end: 5 }], ["host"])!;
    expect(target1.clips.map((c) => c.id)).toEqual(["c1"]);
    expect(target1.media_seals).toEqual({ host: "m+s1" });
    expect(rangeIsCurrent(p, target1)).toBe(true);

    // Mutate clip lane in-place.
    p.clips.tracks.host!.push(
      clipRow({
        id: "c3",
        track_id: "host",
        source_start: 3,
        source_end: 4,
        timeline_start: 3,
        timeline_end: 4,
        range_seal: "s3",
      }),
    );
    expect(rangeIsCurrent(p, target1)).toBe(false);
    const target2 = makeRangeTarget(p, [{ start: 1, end: 25 }], ["host"])!;
    expect(target2.clips.map((c) => c.id)).toEqual(["c1", "c2", "c3"]);
    expect(target2.media_seals).toEqual({ host: "m+s1.s2.s3" });

    // Replace lane array in-place and include NaN clip bounds safely.
    p.clips.tracks.host = [
      c1,
      {
        ...(c2 as ClipRow),
        timeline_start: Number.NaN,
        timeline_end: Number.NaN,
      },
    ];
    const targetNaN = makeRangeTarget(
      p,
      [
        { start: 1, end: 2 },
        { start: 21, end: 22 },
      ],
      ["host"],
    )!;
    expect(targetNaN.clips.map((c) => c.id)).toEqual(["c1"]);
  });

  it("matches unindexed range target across small and large interval counts on 3h scale", () => {
    const trackIds = ["t0", "t1", "t2", "t3"];
    const clipsByTrack: Record<string, ClipRow[]> = {};
    for (const tid of trackIds) {
      clipsByTrack[tid] = Array.from({ length: 900 }, (_, i) =>
        clipRow({
          id: `clip_${tid}_${i}`,
          track_id: tid,
          origin_track_id: tid,
          source_id: null,
          source_start: i * 12.2,
          source_end: i * 12.2 + 12,
          timeline_start: i * 12,
          timeline_end: i * 12 + 12,
          range_seal: i % 10 === 0 ? `r${i}` : undefined,
        }),
      );
    }
    const utterances: CombinedUtterance[] = [];
    const wordCounter = [0, 0, 0, 0];
    for (let u = 0; u < 2400; u += 1) {
      const ti = u % 4;
      const tid = trackIds[ti]!;
      const clipIdx = Math.min(899, Math.floor((u * 4.5) / 12));
      const clip = clipsByTrack[tid]![clipIdx]!;
      const offset = (u * 4.5) % 12;
      const words = Array.from({ length: 13 }, (_, w) => {
        const wi = wordCounter[ti]!++;
        const tl =
          clip.timeline_start + Math.min(11.4, offset * 0.5 + w * 0.25);
        const src = clip.source_start + (tl - clip.timeline_start);
        return {
          word_index: wi,
          text: w === 3 ? "actually" : `w${w}`,
          start: src,
          end: src + 0.2,
          timeline_start: tl,
          timeline_end: tl + 0.2,
          mappable: true,
        };
      });
      utterances.push({
        track_id: tid,
        source_id: null,
        speaker: `S${ti}`,
        start: words[0]!.start,
        end: words.at(-1)!.end,
        timeline_start: words[0]!.timeline_start,
        timeline_end: words.at(-1)!.timeline_end,
        text: words.map((w) => w.text).join(" "),
        words,
      });
    }
    const project = minimalProject({
      tracks: trackIds.map((id) =>
        sampleTrack({ id, range_media_seal: `m_${id}` }),
      ),
      clips: { clip_count: 3600, tracks: clipsByTrack },
      transcript: { utterances },
    });
    const model = scriptModelFor(project).model;
    const hits = findMatches(model.turns, "actually", false);
    expect(hits).toHaveLength(2400);

    // Exercise both few-interval (< lane/8) and many-interval (>= lane/8) branches in makeRangeTarget.
    const cut200 = matchCutOf(project, model, hits.slice(0, 200));
    expect(cut200.cut).toBe(200);
    expect(cut200.skipped).toBe(0);
    expect(cut200.targets).toHaveLength(4);

    const cut800 = matchCutOf(project, model, hits.slice(0, 800));
    expect(cut800.cut).toBe(800);
    expect(cut800.skipped).toBe(0);
    expect(cut800.targets).toHaveLength(4);
    for (const target of cut800.targets) {
      expect(rangeIsCurrent(project, target)).toBe(true);
    }

    // Exercise resolveSelectionRange and resolveTranscriptLaneTarget on a multi-word range.
    const wordSel = {
      kind: "transcriptRange" as const,
      trackId: "t1",
      sourceId: null,
      startWordIndex: 500,
      endWordIndex: 512,
    };
    const resolved = resolveSelectionRange(project, wordSel);
    expect(resolved.reason).toBeNull();
    expect(resolved.targets).toHaveLength(1);
    expect(resolveTranscriptLaneTarget(project, wordSel)).toEqual(
      resolved.targets[0],
    );

    // Direct multi-span target check (many overlapping spans -> binary-search path).
    const manySpans: TimelineSpan[] = Array.from({ length: 300 }, (_, i) => ({
      start: i * 35 + 1,
      end: i * 35 + 2,
    }));
    const multiTarget = makeRangeTarget(project, manySpans, ["t0"]);
    expect(multiTarget?.intervals).toHaveLength(300);
    expect(multiTarget?.clips.length).toBeGreaterThan(200);
  });
});
