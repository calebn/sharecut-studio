import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { rememberFrozenReview } from "../frozenReview";
import { shareProjectKey } from "../shareMode";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { useDawStore } from "./dawStore";
import { resetFeedbackRepeatForTests } from "./uiSlice";

function clip(overrides: Partial<ClipRow> = {}): ClipRow {
  return {
    id: "c1",
    track_id: "host",
    source_start: 0,
    source_end: 60,
    timeline_start: 0,
    timeline_end: 60,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: "src-host",
    source_duration_sec: 60,
    recording_key: "rk-host",
    ...overrides,
  };
}

function beforeAndAfterCut() {
  const before = minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    timeline_duration_sec: 60,
    clips: { tracks: { host: [clip()] }, clip_count: 1 },
  });
  const after = minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    timeline_duration_sec: 55,
    clips: {
      tracks: {
        host: [
          clip({ id: "c1-a", source_end: 5, timeline_end: 5 }),
          clip({
            id: "c1-b",
            source_start: 10,
            source_end: 60,
            timeline_start: 5,
            timeline_end: 55,
          }),
        ],
      },
      clip_count: 2,
    },
  });
  return { before, after };
}

beforeEach(() => {
  rememberFrozenReview("live-tok", false);
  rememberFrozenReview("pinned-tok", false);
  useDawStore.setState({ afterCut: null, sourcePreview: null });
});

afterEach(() => {
  rememberFrozenReview("live-tok", false);
  rememberFrozenReview("pinned-tok", false);
  useDawStore.setState({ afterCut: null, sourcePreview: null });
});

describe("projectSlice playhead anchoring", () => {
  it("anchors playheadSec and bumps playheadSeekRevision on live guest setProject", () => {
    const { before, after } = beforeAndAfterCut();
    useDawStore
      .getState()
      .hydrate(shareProjectKey("live-tok"), before, "comment");
    useDawStore.getState().setPlayheadSec(25);
    const revBefore = useDawStore.getState().playheadSeekRevision;

    useDawStore.getState().setProject(after);

    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revBefore + 1);
  });

  it("also anchors on same-path hydrate for a live guest", () => {
    const { before, after } = beforeAndAfterCut();
    const key = shareProjectKey("live-tok");
    useDawStore.getState().hydrate(key, before, "comment");
    useDawStore.getState().setPlayheadSec(25);
    const revBefore = useDawStore.getState().playheadSeekRevision;

    useDawStore.getState().hydrate(key, after, "comment");

    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revBefore + 1);
  });

  it("does not anchor when frozenReview is true", () => {
    const { before, after } = beforeAndAfterCut();
    rememberFrozenReview("pinned-tok", true);
    useDawStore
      .getState()
      .hydrate(shareProjectKey("pinned-tok"), before, "comment");
    useDawStore.getState().setPlayheadSec(25);
    const revBefore = useDawStore.getState().playheadSeekRevision;

    useDawStore.getState().setProject(after);

    expect(useDawStore.getState().playheadSec).toBe(25);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revBefore);
  });

  it("does not interfere with non-guest host edits", () => {
    const { before, after } = beforeAndAfterCut();
    useDawStore.getState().hydrate("/tmp/host-anchor/episode.sharecut", before);
    useDawStore.getState().setPlayheadSec(25);
    const revBefore = useDawStore.getState().playheadSeekRevision;

    useDawStore.getState().setProject(after);

    expect(useDawStore.getState().playheadSec).toBe(25);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revBefore);
  });

  it("settles cleanly at the new end, pauses, and explains why when an edit truncates past a playing playhead", () => {
    const before = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: { tracks: { host: [clip()] }, clip_count: 1 },
    });
    const truncated = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 15,
      clips: {
        tracks: {
          host: [clip({ id: "c1", source_end: 15, timeline_end: 15 })],
        },
        clip_count: 1,
      },
    });
    useDawStore
      .getState()
      .hydrate(shareProjectKey("live-tok"), before, "comment");
    useDawStore.getState().setPlayheadSec(40);
    useDawStore.getState().setIsPlaying(true);
    const seqBefore = useDawStore.getState().statusAnnouncementSeq;

    useDawStore.getState().setProject(truncated);

    expect(useDawStore.getState().playheadSec).toBe(15);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Playback paused because the episode changed.",
    );
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seqBefore + 1);

    // Same-path hydrate also announces once when truncating active playback.
    resetFeedbackRepeatForTests();
    const key = shareProjectKey("live-tok");
    useDawStore.getState().hydrate(key, before, "comment");
    useDawStore.getState().setPlayheadSec(40);
    useDawStore.getState().setIsPlaying(true);
    const seqHydrate = useDawStore.getState().statusAnnouncementSeq;
    useDawStore.getState().hydrate(key, truncated, "comment");
    expect(useDawStore.getState().playheadSec).toBe(15);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Playback paused because the episode changed.",
    );
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seqHydrate + 1);

    // Already-paused guest clamps without announcing a pause.
    resetFeedbackRepeatForTests();
    useDawStore.getState().hydrate(key, before, "comment");
    useDawStore.getState().setPlayheadSec(40);
    const seqPaused = useDawStore.getState().statusAnnouncementSeq;
    useDawStore.getState().setProject(truncated);
    expect(useDawStore.getState().playheadSec).toBe(15);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seqPaused);
  });

  it("keeps playing when an upstream cut anchors playhead inside the surviving duration", () => {
    const { before, after } = beforeAndAfterCut();
    useDawStore
      .getState()
      .hydrate(shareProjectKey("live-tok"), before, "comment");
    useDawStore.getState().setPlayheadSec(25);
    useDawStore.getState().setIsPlaying(true);

    useDawStore.getState().setProject(after);

    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().isPlaying).toBe(true);
  });
});
