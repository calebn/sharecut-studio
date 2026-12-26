import { beforeEach, describe, expect, it } from "vitest";
import { first } from "../test/at";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import {
  programOverlay,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ClipRow, ProjectView } from "../types/project";
import { resetDocumentAuthority } from "./authorityState";
import {
  beginDocumentDraft,
  clearPreviewDraft,
  finishDocumentDraft,
  hasPendingRipple,
  overlayDocumentDrafts,
  setPreviewDraft,
} from "./pendingDrafts";

beforeEach(() => resetDocumentAuthority("/tmp/drafts.json"));
const project = () =>
  minimalProject({ tracks: [sampleTrack({ id: "a", fader_db: 0 })] });
describe("pending document display drafts", () => {
  it("rejects nonfinite values and wrong envelope lanes without changing the authoritative view", () => {
    const before = project();
    for (const value of [NaN, Infinity, -Infinity]) {
      beginDocumentDraft("fader", "SetTrackFader", {
        track_id: "a",
        fader_db: value,
      });
      beginDocumentDraft("move", "MoveClips", {
        clips: [{ track_id: "a", clip_id: "clip", timeline_start: value }],
      });
      beginDocumentDraft("point", "SetEnvelope", {
        track_id: "a",
        points: [{ id: "p", time: 0, value }],
      });
    }
    beginDocumentDraft("lane", "SetEnvelope", {
      track_id: "a",
      parameter: "pan",
      points: [{ id: "p", time: 0, value: 1 }],
    });
    expect(overlayDocumentDrafts(before)).toBe(before);
  });
  it("finishes only the acknowledged field draft and clears all drafts on scope change", () => {
    const before = project();
    beginDocumentDraft("older", "SetTrackFader", {
      track_id: "a",
      fader_db: -2,
    });
    beginDocumentDraft("newer", "SetTrackFader", {
      track_id: "a",
      fader_db: -4,
    });
    beginDocumentDraft("mute", "SetTrackMute", { track_id: "a", muted: true });
    finishDocumentDraft("older");
    expect(overlayDocumentDrafts(before).tracks[0]).toMatchObject({
      fader_db: -4,
      muted: true,
    });
    finishDocumentDraft("newer");
    expect(overlayDocumentDrafts(before).tracks[0]).toMatchObject({
      fader_db: 0,
      muted: true,
    });
    resetDocumentAuthority("/tmp/other.json");
    expect(overlayDocumentDrafts(before)).toBe(before);
  });
  it("bounds the total retained geometry before admitting another draft", () => {
    const clips = Array.from({ length: 10_000 }, (_, i) => ({
      track_id: "a",
      clip_id: String(i),
      timeline_start: i,
    }));
    beginDocumentDraft("one", "MoveClips", { clips });
    beginDocumentDraft("two", "MoveClips", { clips });
    expect(() => beginDocumentDraft("three", "MoveClips", { clips })).toThrow(
      /pending edits/,
    );
    finishDocumentDraft("one");
    expect(() =>
      beginDocumentDraft("three", "MoveClips", { clips }),
    ).not.toThrow();
  });
  it("does not let an older outbox replay replace the latest collapsed field draft", () => {
    const before = project();
    beginDocumentDraft("old", "SetTrackFader", { track_id: "a", fader_db: -2 });
    beginDocumentDraft("new", "SetTrackFader", { track_id: "a", fader_db: -4 });
    beginDocumentDraft(
      "old",
      "SetTrackFader",
      { track_id: "a", fader_db: -2 },
      true,
    );
    finishDocumentDraft("old");
    expect(first(overlayDocumentDrafts(before).tracks).fader_db).toBe(-4);
    beginDocumentDraft(
      "new",
      "SetTrackFader",
      { track_id: "a", fader_db: -4 },
      true,
    );
    finishDocumentDraft("new");
    expect(overlayDocumentDrafts(before)).toBe(before);
  });
  it("shows a queued clip fade over a snapshot that does not hold it yet", () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "a" })],
      clips: {
        tracks: { a: [clipRow({ id: "c", track_id: "a", fade_in_ms: 5 })] },
        clip_count: 1,
      },
    });
    beginDocumentDraft("fade", "SetClipFade", {
      clip_id: "c",
      fade_in_ms: 40,
      fade_out_ms: 7,
    });
    expect(overlayDocumentDrafts(base).clips.tracks.a?.[0]).toMatchObject({
      fade_in_ms: 40,
      fade_out_ms: 7,
    });
    beginDocumentDraft("bad", "SetClipFade", {
      clip_id: "c",
      fade_in_ms: Number.NaN,
      fade_out_ms: 7,
    });
    finishDocumentDraft("fade");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });
  it("shows a clicked fade curve at once and ignores an unknown one", () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "a" })],
      clips: {
        tracks: { a: [clipRow({ id: "c", track_id: "a" })] },
        clip_count: 1,
      },
    });
    beginDocumentDraft("fade", "SetClipFade", {
      clip_id: "c",
      fade_in_ms: 0,
      fade_out_ms: 0,
      fade_out_curve: "s",
      fade_in_curve: "bogus",
    });
    const clip = overlayDocumentDrafts(base).clips.tracks.a?.[0];
    expect(clip?.fade_out_curve).toBe("s");
    expect(clip).not.toHaveProperty("fade_in_curve");
    finishDocumentDraft("fade");
  });
  it("shows a queued clip gain over a snapshot that does not hold it yet", () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "a" })],
      clips: {
        tracks: {
          a: [
            clipRow({ id: "c", track_id: "a" }),
            clipRow({ id: "d", track_id: "a", gain_db: -3 }),
          ],
        },
        clip_count: 2,
      },
    });
    beginDocumentDraft("gain", "SetClipGain", { clip_id: "c", gain_db: 6 });
    expect(overlayDocumentDrafts(base).clips.tracks.a?.[0]?.gain_db).toBe(6);
    beginDocumentDraft("bad", "SetClipGain", {
      clip_id: "c",
      gain_db: Number.NaN,
    });
    finishDocumentDraft("gain");
    expect(overlayDocumentDrafts(base)).toBe(base);
    beginDocumentDraft("many", "SetClipsGain", {
      gains: [
        { clip_id: "c", gain_db: 2 },
        { clip_id: "d", gain_db: 0 },
        { clip_id: "missing", gain_db: 1 },
      ],
    });
    const lane = overlayDocumentDrafts(base).clips.tracks.a;
    expect(lane?.map((clip) => clip.gain_db ?? 0)).toEqual([2, 0]);
    beginDocumentDraft("bad-many", "SetClipsGain", {
      gains: [{ clip_id: "c", gain_db: "x" }],
    });
    finishDocumentDraft("many");
    expect(overlayDocumentDrafts(base)).toBe(base);
    beginDocumentDraft("ar", "SetClipAutoReduction", {
      clip_id: "c",
      auto_reduction: false,
    });
    expect(
      overlayDocumentDrafts(base).clips.tracks.a?.[0]?.auto_reduction,
    ).toBe(false);
    beginDocumentDraft("bad-ar", "SetClipAutoReduction", {
      clip_id: "c",
      auto_reduction: "no",
    });
    finishDocumentDraft("ar");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });
  it("lays a held preview over whatever project it is given, until it is cleared", () => {
    const before = project();
    const owner = Symbol("k");
    setPreviewDraft("k", owner, (p) => ({
      ...p,
      tracks: p.tracks.map((t) => ({ ...t, fader_db: -9 })),
    }));
    expect(overlayDocumentDrafts(before).tracks[0]?.fader_db).toBe(-9);
    const newer = minimalProject({
      tracks: [sampleTrack({ id: "a", fader_db: 3, label: "newer" })],
    });
    expect(overlayDocumentDrafts(newer).tracks[0]).toMatchObject({
      fader_db: -9,
      label: "newer",
    });
    expect(clearPreviewDraft("k", Symbol("other"))).toBe(false);
    expect(overlayDocumentDrafts(before).tracks[0]?.fader_db).toBe(-9);
    expect(clearPreviewDraft("k", owner)).toBe(true);
    expect(clearPreviewDraft("k", owner)).toBe(false);
    expect(overlayDocumentDrafts(before)).toBe(before);
  });
  it("keeps a preview over a command draft that was begun after it", () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "a", fader_db: 0 })],
    });
    const owner = Symbol("k");
    setPreviewDraft("k", owner, (p) => ({
      ...p,
      tracks: p.tracks.map((t) => ({ ...t, fader_db: -9 })),
    }));
    beginDocumentDraft("cmd", "SetTrackFader", {
      track_id: "a",
      fader_db: -3,
    });
    expect(overlayDocumentDrafts(base).tracks[0]?.fader_db).toBe(-9);
    expect(overlayDocumentDrafts(base, false).tracks[0]?.fader_db).toBe(-3);
    clearPreviewDraft("k", owner);
    finishDocumentDraft("cmd");
  });
  it("shows the trimmed new project name until the command finishes", () => {
    const before = project();
    beginDocumentDraft("rename", "RenameProject", { name: "  Finale " });
    expect(overlayDocumentDrafts(before).meta.name).toBe("Finale");
    expect(before.meta.name).not.toBe("Finale");
    finishDocumentDraft("rename");
    expect(overlayDocumentDrafts(before)).toBe(before);
  });
});

describe("a queued pending-edit range draft", () => {
  const saved = pendingEditView({
    id: "p1",
    track_id: "a",
    track_ids: ["a"],
    source_start: 20,
    source_end: 24,
    source_start_timeline: 20,
    source_end_timeline: 24,
    timeline_start: 20,
    timeline_end: 24,
    timeline_spans: [{ start: 20, end: 24 }],
  });
  const base = minimalProject({
    tracks: [sampleTrack({ id: "a" })],
    pending_edits: [saved],
  });
  const range = (p: typeof base) => {
    const e = first(p.pending_edits);
    return [e.source_start, e.source_end, e.timeline_end];
  };
  const expected = {
    track_id: "a",
    type: "remove",
    timebase: "source",
    start: 20,
    end: 24,
  };
  const save = (id: string, payload: Record<string, unknown>) =>
    beginDocumentDraft(id, "UpdatePendingEdit", {
      id: "p1",
      start: 20,
      end: 24,
      snap: false,
      ...payload,
    });

  it("shows the saved range over a snapshot that does not hold it yet, until its command finishes", () => {
    save("c1", { end: 25, expected });
    expect(range(overlayDocumentDrafts(base))).toEqual([20, 25, 25]);
    finishDocumentDraft("c1");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });

  it("collapses a second save of the same edit, and finishing the older command keeps the newer", () => {
    save("c1", { end: 25, expected });
    save("c2", { end: 26, expected });
    expect(range(overlayDocumentDrafts(base))).toEqual([20, 26, 26]);
    finishDocumentDraft("c1");
    expect(range(overlayDocumentDrafts(base))).toEqual([20, 26, 26]);
    finishDocumentDraft("c2");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });

  it("holds both bounds when the save carries no baseline", () => {
    save("c1", { start: 19, end: 25 });
    expect(range(overlayDocumentDrafts(base))).toEqual([19, 25, 25]);
  });

  it("holds only the bound that differs from the baseline, so a peer retime of the other stands", () => {
    save("c1", { start: 20, end: 25, expected });
    const peer = {
      ...base,
      pending_edits: [
        {
          ...saved,
          source_start: 18,
          source_start_timeline: 18,
          timeline_start: 18,
          timeline_spans: [{ start: 18, end: 24 }],
        },
      ],
    };
    const shown = first(overlayDocumentDrafts(peer).pending_edits);
    expect([shown.source_start, shown.source_end]).toEqual([18, 25]);
  });

  it("registers nothing for a snapped save, a split save, an unchanged range or a bad value", () => {
    save("snap", { snap: true, end: 25 });
    save("split", { track_ids: ["a", "b"], end: 25 });
    save("same", { expected });
    save("nan", { end: Number.NaN });
    save("inf", { start: Number.POSITIVE_INFINITY });
    save("text", { end: "25" });
    beginDocumentDraft("noid", "UpdatePendingEdit", {
      start: 20,
      end: 25,
      snap: false,
    });
    expect(overlayDocumentDrafts(base)).toBe(base);
  });

  it("does not let a replay replace a newer save of the same edit", () => {
    save("newer", { end: 26, expected });
    beginDocumentDraft(
      "older",
      "UpdatePendingEdit",
      { id: "p1", start: 20, end: 25, snap: false, expected },
      true,
    );
    expect(range(overlayDocumentDrafts(base))).toEqual([20, 26, 26]);
  });

  it("lays a held start-edge preview over an end-edge draft", () => {
    save("c1", { end: 25, expected });
    const owner = Symbol("start");
    setPreviewDraft("start", owner, (p) => ({
      ...p,
      pending_edits: p.pending_edits.map((e) => ({
        ...e,
        source_start: 21,
      })),
    }));
    const shown = first(overlayDocumentDrafts(base).pending_edits);
    expect([shown.source_start, shown.source_end]).toEqual([21, 25]);
    expect(
      first(overlayDocumentDrafts(base, false).pending_edits).source_start,
    ).toBe(20);
    clearPreviewDraft("start", owner);
  });

  it("holds both bounds of two queued saves on alternating edges until each command finishes", () => {
    save("c1", { end: 25, expected });
    save("c2", {
      start: 19,
      end: 25,
      expected: { ...expected, end: 25 },
    });
    expect(range(overlayDocumentDrafts(base))).toEqual([19, 25, 25]);
    finishDocumentDraft("c1");
    expect(range(overlayDocumentDrafts(base))).toEqual([19, 24, 24]);
    finishDocumentDraft("c2");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });

  it("drops a failed first save's bound and keeps the second save's", () => {
    save("c1", { end: 25, expected });
    save("c2", { start: 19, expected: { ...expected, end: 25 } });
    finishDocumentDraft("c1");
    expect(range(overlayDocumentDrafts(base))).toEqual([19, 24, 24]);
  });

  it("keeps a replayed older save of one edge beside a newer save of the other", () => {
    save("newer", { start: 19, expected });
    beginDocumentDraft(
      "older",
      "UpdatePendingEdit",
      { id: "p1", start: 20, end: 25, snap: false, expected },
      true,
    );
    expect(range(overlayDocumentDrafts(base))).toEqual([19, 25, 25]);
  });

  it.each([
    [
      "start, end, start",
      [
        ["start", 21],
        ["end", 30],
        ["start", 26],
      ],
      [26, 30],
    ],
    [
      "end, start, end",
      [
        ["end", 30],
        ["start", 26],
        ["end", 27],
      ],
      [26, 27],
    ],
    [
      "a final range that is inverted",
      [
        ["end", 30],
        ["start", 26],
        ["end", 25],
      ],
      [20, 24],
    ],
  ] as const)(
    "judges the combined range whatever order the saves queued: %s",
    (_name, steps, want) => {
      steps.forEach(([edge, value], i) => {
        save(`c${i}`, { [edge]: value, expected });
      });
      const shown = first(overlayDocumentDrafts(base).pending_edits);
      expect([shown.source_start, shown.source_end]).toEqual(want);
    },
  );

  it("is cleared by a scope change", () => {
    save("c1", { end: 25, expected });
    resetDocumentAuthority("/tmp/other.json");
    expect(overlayDocumentDrafts(base)).toBe(base);
  });
});

describe("a queued clip-edge trim draft", () => {
  const lane = (
    id: string,
    rows: [string, number, number, number, number][],
  ): ClipRow[] =>
    rows.map(([clip, tl, tlEnd, src, srcEnd]) =>
      clipRow({
        id: clip,
        track_id: id,
        timeline_start: tl,
        timeline_end: tlEnd,
        source_start: src,
        source_end: srcEnd,
        source_duration_sec: 60,
      }),
    );
  const base = () =>
    minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      clips: {
        tracks: {
          host: lane("host", [
            ["h1", 0, 10, 0, 10],
            ["h2", 12, 20, 12, 20],
          ]),
          guest: lane("guest", [
            ["g1", 0, 20, 0, 20],
            ["g2", 25, 30, 30, 35],
          ]),
        },
        clip_count: 4,
      },
    });
  const spans = (project: ProjectView, track: string) =>
    (project.clips.tracks[track] ?? []).map((c) => [
      c.timeline_start,
      c.timeline_end,
      c.source_start,
      c.source_end,
    ]);
  const trim = (clip_id: string, edge: "in" | "out", source_sec: number) => ({
    clip_id,
    edge,
    source_sec,
    mode: "ripple",
    expected_token: "token",
  });

  it("shows the ripple the server will apply, on every dialogue track, until the command finishes", () => {
    const saved = base();
    beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", 8));
    const shown = overlayDocumentDrafts(saved);
    expect(spans(shown, "host")).toEqual([
      [0, 8, 0, 8],
      [10, 18, 12, 20],
    ]);
    expect(spans(shown, "guest")).toEqual([
      [0, 8, 0, 8],
      [8, 18, 10, 20],
      [23, 28, 30, 35],
    ]);
    finishDocumentDraft("trim");
    expect(overlayDocumentDrafts(saved)).toBe(saved);
  });

  it.each([
    ["takes out", 8, [12, 15], [0, 10]],
    ["puts in", 12, [16, 19], [0, 14]],
  ])(
    "moves the overlays and shots along when it %s time",
    (_, to, overlay, shot) => {
      const video = programView({
        shots: [programShot("s1", 0, 12, "camA")],
        overlays: [programOverlay("photo", 14, 17)],
      });
      beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", to));
      const shown = overlayDocumentDrafts({ ...base(), video });
      // Once, also when it is laid over what is on screen already.
      for (const project of [shown, overlayDocumentDrafts(shown)]) {
        expect(project.video).toEqual({
          ...video,
          shots: [{ ...video.shots[0], start: shot[0], end: shot[1] }],
          overlays: [
            { ...video.overlays[0], start: overlay[0], end: overlay[1] },
          ],
        });
      }
    },
  );

  it("is a ripple on its way until the command finishes, unless it leaves a gap", () => {
    beginDocumentDraft("gap", "TrimClipEdge", {
      ...trim("h1", "out", 9),
      mode: "gap",
    });
    expect(hasPendingRipple()).toBe(false);
    beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", 8));
    expect(hasPendingRipple()).toBe(true);
    finishDocumentDraft("trim");
    expect(hasPendingRipple()).toBe(false);
  });

  it("ends the timeline at the last clip, as the saved trim does", () => {
    beginDocumentDraft("trim", "TrimClipEdge", trim("h2", "out", 18));
    expect(overlayDocumentDrafts(base()).timeline_duration_sec).toBe(28);
  });

  it("trims an in edge and ripples what follows", () => {
    beginDocumentDraft("trim", "TrimClipEdge", trim("h2", "in", 14));
    expect(spans(overlayDocumentDrafts(base()), "host")).toEqual([
      [0, 10, 0, 10],
      [12, 18, 14, 20],
    ]);
  });

  it("clamps to the limits the server clamps to (the next clip's source of the same recording)", () => {
    beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", 500));
    expect(spans(overlayDocumentDrafts(base()), "host")[0]).toEqual([
      0, 12, 0, 12,
    ]);
  });

  it("is invisible once the saved project holds the trim", () => {
    beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", 8));
    const answered = overlayDocumentDrafts(base());
    expect(overlayDocumentDrafts(answered)).toEqual(answered);
  });

  it("applies two queued trims in order, and finishing the older keeps the newer", () => {
    beginDocumentDraft("first", "TrimClipEdge", trim("h1", "out", 8));
    beginDocumentDraft("second", "TrimClipEdge", trim("h1", "out", 6));
    expect(spans(overlayDocumentDrafts(base()), "host")[0]).toEqual([
      0, 6, 0, 6,
    ]);
    finishDocumentDraft("first");
    expect(spans(overlayDocumentDrafts(base()), "host")[0]).toEqual([
      0, 6, 0, 6,
    ]);
    finishDocumentDraft("second");
    expect(spans(overlayDocumentDrafts(base()), "host")[0]).toEqual([
      0, 10, 0, 10,
    ]);
  });

  it("shows nothing for a bad value, edge or mode, or a clip that is not there", () => {
    const saved = base();
    beginDocumentDraft("nan", "TrimClipEdge", trim("h1", "out", Number.NaN));
    beginDocumentDraft("edge", "TrimClipEdge", {
      ...trim("h1", "out", 8),
      edge: "mid",
    });
    beginDocumentDraft("mode", "TrimClipEdge", {
      ...trim("h1", "out", 8),
      mode: "slide",
    });
    beginDocumentDraft("gone", "TrimClipEdge", trim("nope", "out", 8));
    expect(overlayDocumentDrafts(saved)).toBe(saved);
  });

  it("shows nothing for a trim that would move a clip before the timeline starts", () => {
    const saved = base();
    beginDocumentDraft("early", "TrimClipEdge", trim("h2", "in", 0));
    expect(() => overlayDocumentDrafts(saved)).not.toThrow();
  });

  it("holds a gap trim without moving the lanes beside it", () => {
    beginDocumentDraft("gap", "TrimClipEdge", {
      ...trim("h1", "out", 8),
      mode: "gap",
    });
    const shown = overlayDocumentDrafts(base());
    expect(spans(shown, "host")[0]).toEqual([0, 8, 0, 8]);
    expect(spans(shown, "guest")).toEqual(spans(base(), "guest"));
  });

  it("keeps a replayed trim and is cleared by a scope change", () => {
    beginDocumentDraft("trim", "TrimClipEdge", trim("h1", "out", 8), true);
    expect(spans(overlayDocumentDrafts(base()), "host")[0]).toEqual([
      0, 8, 0, 8,
    ]);
    resetDocumentAuthority("/tmp/other.json");
    const saved = base();
    expect(overlayDocumentDrafts(saved)).toBe(saved);
  });
});
