import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { movingLikeTheQueue } from "../test/queueDraft";
import type { ClipRow, TrackView } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import {
  _resetTrackMutateChainForTests,
  registerDawCommands,
} from "./register";

vi.mock("../api", () => ({
  moveClips: vi.fn(async () => null),
  setTrackMuteCommand: vi.fn(async () => ({})),
  undoHistory: vi.fn(async () => null),
}));
const track = (id: string): TrackView => ({
  id,
  label: id,
  role: "dialogue",
  speaker: null,
  gain_db: 0,
  muted: false,
  duration_sec: 20,
  fx_count: 0,
  stem_is_fresh: true,
});
const clip = (id: string, t: string, start: number): ClipRow => ({
  id,
  track_id: t,
  source_start: 0,
  source_end: 2,
  timeline_start: start,
  timeline_end: start + 2,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  source_id: null,
  source_duration_sec: null,
  recording_key: null,
});
const MOVE = {
  clips: [{ clip_id: "c1", timeline_start: 4, track_id: "guest" }],
};

describe("a clip moved to another track, then put back", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    _resetTrackMutateChainForTests();
    vi.mocked(api.setTrackMuteCommand).mockClear();
    vi.mocked(api.moveClips).mockImplementation(
      movingLikeTheQueue(async () => null),
    );
    useDawStore.getState().hydrate(
      "/tmp/ep",
      minimalProject({
        tracks: [track("host"), track("guest")],
        clips: {
          clip_count: 1,
          tracks: { host: [clip("c1", "host", 0)], guest: [] },
        },
      }),
    );
    useDawStore.setState({
      guestMode: null,
      shareCapabilities: null,
      feedbackToast: null,
    });
    useDawStore
      .getState()
      .setSelection({ kind: "clip", id: "c1", trackId: "host" }, null);
  });
  it("M mutes the clip's own track", async () => {
    await execute("track.muteToggle", {}, { skipWhen: true });
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls[0]?.[1]).toBe("host");
  });
  it("refused move: M still mutes the track the clip is on", async () => {
    vi.mocked(api.moveClips).mockImplementationOnce(
      movingLikeTheQueue(() => Promise.reject(new Error("nope"))),
    );
    await execute("edit.moveClips", MOVE, { skipWhen: true });
    expect(useDawStore.getState().project?.clips.tracks.host?.[0]?.id).toBe(
      "c1",
    );
    await execute("track.muteToggle", {}, { skipWhen: true });
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls[0]?.[1]).toBe("host");
  });
  it("undone move: M mutes, S solos the track the clip is back on", async () => {
    const before = useDawStore.getState().project!;
    await execute("edit.moveClips", MOVE, { skipWhen: true });
    // What Undo's reply shows.
    useDawStore
      .getState()
      .setProject({ ...before, revision: undefined } as typeof before);
    expect(useDawStore.getState().project?.clips.tracks.host?.[0]?.id).toBe(
      "c1",
    );
    await execute("track.soloToggle", {}, { skipWhen: true });
    expect(useDawStore.getState().soloTracks).toEqual({ host: true });
    await execute("track.muteToggle", {}, { skipWhen: true });
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls[0]?.[1]).toBe("host");
  });
  it("moved while an earlier moment is shown: M mutes the track it is on now", async () => {
    const live = useDawStore.getState().project!;
    useDawStore.getState().setHistoryPreview({
      target: {} as never,
      rowKey: "r",
      label: "Before the clip",
      at: null,
      headAtOpen: "h0" as never,
      landedAtOpen: 0,
      error: null,
      data: { view: { clips: { clip_count: 0, tracks: {} } } } as never,
    });
    useDawStore.getState().setProject({
      ...live,
      clips: {
        clip_count: 1,
        tracks: { host: [], guest: [clip("c1", "guest", 4)] },
      },
    });
    useDawStore.getState().setHistoryPreview(null);
    await execute("track.muteToggle", {}, { skipWhen: true });
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls[0]?.[1]).toBe("guest");
  });
});
