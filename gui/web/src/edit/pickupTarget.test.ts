import { describe, expect, it } from "vitest";
import { EDIT_SELECTIONS, editFixtureProject } from "../test/actionBarFixtures";
import { clipRow, minimalProject } from "../test/fixtures";
import {
  replaceableSpan,
  replaceTargetOf,
  resolveParkedTarget,
  SCRIPT_MAX_CHARS,
  scriptOf,
  sourceMapOf,
} from "./pickupTarget";

describe("scriptOf", () => {
  it("quotes the selected words between ellipses", () => {
    expect(scriptOf(EDIT_SELECTIONS.liveWords, editFixtureProject())).toBe(
      "…this…",
    );
  });

  it("is absent without words", () => {
    expect(
      scriptOf(EDIT_SELECTIONS.rangeOnAllTracks, editFixtureProject()),
    ).toBeUndefined();
  });

  it("cuts a long selection to the cap and keeps the closing ellipsis", () => {
    const project = editFixtureProject();
    const word = project.transcript?.utterances[0]?.words?.find(
      (entry) => entry.word_index === 2,
    );
    if (!word) throw new Error("fixture word missing");
    word.text = "long ".repeat(100);
    const line = scriptOf(EDIT_SELECTIONS.liveWords, project) ?? "";
    expect(line.startsWith("…long")).toBe(true);
    expect(line.endsWith("…")).toBe(true);
    expect(line.length).toBeLessThanOrEqual(SCRIPT_MAX_CHARS + 2);
  });
});

describe("replaceableSpan", () => {
  it("allows a pickup through the canonical timeline end after the last clip", () => {
    const trackId = "mira-voice";
    const project = minimalProject({
      timeline_duration_sec: 10,
      clips: {
        clip_count: 1,
        tracks: { [trackId]: [clipRow({ timeline_end: 5 })] },
      },
    });
    const span = { start: 4, end: 10, trackIds: [trackId] };

    expect(replaceableSpan(span, project)).toEqual(span);
    expect(replaceableSpan({ ...span, end: 10.01 }, project)).toBeNull();
  });
});

describe("resolveParkedTarget", () => {
  const trackId = "t1";
  const projectOf = (clips: ReturnType<typeof clipRow>[]) =>
    minimalProject({
      timeline_duration_sec: 100,
      clips: { clip_count: clips.length, tracks: { [trackId]: clips } },
    });
  const whole = () =>
    projectOf([
      clipRow({
        id: "a",
        track_id: trackId,
        source_id: "src",
        source_start: 0,
        source_end: 100,
        timeline_start: 0,
        timeline_end: 100,
      }),
    ]);
  const span = { start: 20, end: 30, trackIds: [trackId] };
  const parked = (project: ReturnType<typeof whole>) => ({
    ...replaceTargetOf(span, "…a…"),
    source_map: sourceMapOf(project, 20, 30, [trackId]),
  });

  it("maps the window to whole-millisecond source spans", () => {
    expect(sourceMapOf(whole(), 20, 30, [trackId])).toEqual([
      {
        track_id: trackId,
        source_id: "src",
        src_lo_ms: 20000,
        src_hi_ms: 30000,
        tl_lo_ms: 20000,
        tl_hi_ms: 30000,
      },
    ]);
  });

  it("is ok on an unchanged project and sends the wire without the client fields", () => {
    const project = whole();
    expect(resolveParkedTarget(parked(project), project)).toEqual({
      kind: "ok",
      wire: {
        kind: "replace",
        from_sec: 20,
        to_sec: 30,
        track_ids: [trackId],
      },
    });
  });

  it("is gone when a cut before the span shifts the words", () => {
    const before = whole();
    const target = parked(before);
    const after = projectOf([
      clipRow({
        id: "a",
        track_id: trackId,
        source_id: "src",
        source_start: 0,
        source_end: 10,
        timeline_start: 0,
        timeline_end: 10,
      }),
      clipRow({
        id: "b",
        track_id: trackId,
        source_id: "src",
        source_start: 15,
        source_end: 100,
        timeline_start: 10,
        timeline_end: 95,
      }),
    ]);
    expect(resolveParkedTarget(target, after)).toEqual({ kind: "gone" });
  });

  it("is gone when a cut falls inside the span", () => {
    const target = parked(whole());
    const after = projectOf([
      clipRow({
        id: "a",
        track_id: trackId,
        source_id: "src",
        source_start: 0,
        source_end: 25,
        timeline_start: 0,
        timeline_end: 25,
      }),
      clipRow({
        id: "b",
        track_id: trackId,
        source_id: "src",
        source_start: 27,
        source_end: 100,
        timeline_start: 25,
        timeline_end: 98,
      }),
    ]);
    expect(resolveParkedTarget(target, after)).toEqual({ kind: "gone" });
  });

  it("is ok when the clips are re-split with new ids over the same source", () => {
    const target = parked(whole());
    const after = projectOf([
      clipRow({
        id: "x",
        track_id: trackId,
        source_id: "src",
        source_start: 0,
        source_end: 25,
        timeline_start: 0,
        timeline_end: 25,
      }),
      clipRow({
        id: "y",
        track_id: trackId,
        source_id: "src",
        source_start: 25,
        source_end: 100,
        timeline_start: 25,
        timeline_end: 100,
      }),
    ]);
    expect(resolveParkedTarget(target, after).kind).toBe("ok");
  });

  it("is gone when an insert's playhead now sits on other audio", () => {
    const before = whole();
    const target = {
      kind: "insert" as const,
      at_sec: 20,
      source_map: sourceMapOf(before, 20, 20, [trackId]),
    };
    const after = projectOf([
      clipRow({
        id: "a",
        track_id: trackId,
        source_id: "src",
        source_start: 5,
        source_end: 100,
        timeline_start: 0,
        timeline_end: 95,
      }),
    ]);
    expect(resolveParkedTarget(target, before)).toEqual({
      kind: "ok",
      wire: { kind: "insert", at_sec: 20 },
    });
    expect(resolveParkedTarget(target, after)).toEqual({ kind: "gone" });
  });

  it("is ok for a target with no source map, and gone when the span left the timeline", () => {
    const project = whole();
    expect(resolveParkedTarget({ kind: "start" }, project)).toEqual({
      kind: "ok",
      wire: { kind: "start" },
    });
    expect(resolveParkedTarget(replaceTargetOf(span), project).kind).toBe("ok");
    expect(
      resolveParkedTarget({ ...replaceTargetOf(span), to_sec: 500 }, project),
    ).toEqual({ kind: "gone" });
  });
});
