import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import {
  currentServerClockOffsetMs,
  resetServerClock,
  setServerClockOffsetForTests,
} from "../presence/clock";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
  sessionClient,
} from "../test/fixtures";
import type { SessionState } from "../types/session";
import { LANE_HEIGHT_STORAGE_KEY } from "../utils/laneHeightPref";
import { estimateTimelineViewportWidth, useDawStore } from "./dawStore";
import { selectedClipIdsOf } from "./selection";
import { timelineViewportRegistry } from "./timelineViewportRegistry";
import { SPOKEN_JOB_RESULT_LIMIT } from "./uiSlice";

function testTimelineElement(el: HTMLElement | null) {
  timelineViewportRegistry.setTimelineElement(el);
  return {};
}

describe("dawStore timeline viewport width", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    timelineViewportRegistry.clear();
    useDawStore.setState({ shellBreakpoint: "desktop" });
  });

  it("estimates the time column per shell", () => {
    vi.stubGlobal("visualViewport", { width: 1280 });
    expect(estimateTimelineViewportWidth("desktop")).toBe(780);
    expect(estimateTimelineViewportWidth("tablet")).toBe(1080);
    expect(estimateTimelineViewportWidth("phone")).toBe(1280);
    vi.stubGlobal("visualViewport", { width: 300 });
    expect(estimateTimelineViewportWidth("desktop")).toBe(200);
  });

  it("starts at a non-zero width before the timeline measures", () => {
    expect(useDawStore.getInitialState().timelineViewportWidth).toBeGreaterThan(
      0,
    );
  });

  it("resets a stale measured width to the current shell's estimate", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    useDawStore.setState({
      shellBreakpoint: "phone",
      timelineViewportWidth: 777,
    });
    useDawStore.getState().resetTimelineViewportWidth();
    expect(useDawStore.getState().timelineViewportWidth).toBe(390);
  });

  it("follows a shell breakpoint change before the timeline measures", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    useDawStore.setState({
      ...testTimelineElement(null),
      timelineViewportWidth: 777,
    });
    useDawStore.getState().setShellBreakpoint("phone");
    expect(useDawStore.getState().timelineViewportWidth).toBe(390);
  });

  it("keeps a measured width across a shell breakpoint change", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    const el = document.createElement("div");
    Object.defineProperty(el, "clientWidth", { value: 777 });
    useDawStore.setState({
      ...testTimelineElement(el),
      timelineViewportWidth: 777,
    });
    useDawStore.getState().setShellBreakpoint("phone");
    expect(useDawStore.getState().timelineViewportWidth).toBe(777);
  });

  it("stores the new shell's estimate when a registered timeline measures 0", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    // A remounted timeline that measured 0 under the old (desktop) shell.
    const el = document.createElement("div");
    Object.defineProperty(el, "clientWidth", { value: 0 });
    useDawStore.setState({
      shellBreakpoint: "desktop",
      ...testTimelineElement(el),
      timelineViewportWidth: estimateTimelineViewportWidth("desktop"),
    });
    useDawStore.getState().setShellBreakpoint("phone");
    expect(useDawStore.getState().timelineViewportWidth).toBe(390);
  });

  it("stores the shell estimate for a zero-width measure", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    useDawStore.setState({
      shellBreakpoint: "phone",
      timelineViewportWidth: 777,
    });
    useDawStore.getState().setTimelineViewportWidth(0);
    expect(useDawStore.getState().timelineViewportWidth).toBe(390);
    useDawStore.getState().setTimelineViewportWidth(640);
    expect(useDawStore.getState().timelineViewportWidth).toBe(640);
  });
});

beforeEach(() => {
  useDawStore.setState({ lastAppliedAgentSelectionSeq: 0 });
});

function agentSession(partial: Partial<SessionState> = {}): SessionState {
  return {
    version: 1,
    server_seq: 0,
    origin: "agent",
    last_role: "agent",
    updated_at_ns: 0,
    last_command_id: "c1",
    playhead_sec: 5,
    is_playing: true,
    audition_mode: "mix",
    region: { start_sec: 4, end_sec: 8 },
    source: null,
    track_id: null,
    query: null,
    match_index: null,
    selection: null,
    viewer_mute: {},
    solo_tracks: {},
    tier: null,
    dry_run: false,
    ...partial,
  };
}

describe("dawStore listen-first transport", () => {
  it("records the play start on each start edge only", () => {
    const s = () => useDawStore.getState();
    s().setPlayheadSec(10);
    s().togglePlaying();
    expect(s().playStartSec).toBe(10);
    s().setPlayheadSec(25);
    s().setIsPlaying(true);
    expect(s().playStartSec).toBe(10);
    s().togglePlaying();
    expect(s().playheadSec).toBe(25);
    expect(s().playStartSec).toBe(10);
  });

  it("a seek while paused clears the play start", () => {
    const s = () => useDawStore.getState();
    s().setPlayheadSec(10);
    s().togglePlaying();
    s().togglePlaying();
    expect(s().playStartSec).toBe(10);
    s().setPlayheadSec(30);
    expect(s().playStartSec).toBeNull();
  });

  it("beginAudition starts from the audition start", () => {
    useDawStore.getState().beginAudition({ playheadSec: 4, untilSec: 8 });
    expect(useDawStore.getState().playStartSec).toBe(4);
  });

  it("an agent session that starts playback records its playhead", () => {
    useDawStore.setState({ isPlaying: false, playStartSec: null });
    useDawStore
      .getState()
      .applyAgentSession(agentSession({ playhead_sec: 7, is_playing: true }));
    expect(useDawStore.getState().playStartSec).toBe(7);
  });

  it("an agent pause puts a shuttled rate back to 1x", () => {
    useDawStore.setState({
      isPlaying: true,
      playbackRate: 2,
      followingClientId: null,
    });
    useDawStore
      .getState()
      .applyAgentSession(agentSession({ is_playing: false }));
    expect(useDawStore.getState().playbackRate).toBe(1);
  });

  it("an agent pause puts a shuttled rate back to the chosen speed", () => {
    useDawStore.getState().setPlaybackSpeed(1.5);
    useDawStore.setState({ isPlaying: true, playbackRate: 4 });
    useDawStore
      .getState()
      .applyAgentSession(agentSession({ is_playing: false }));
    expect(useDawStore.getState().playbackRate).toBe(1.5);
    useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
    localStorage.clear();
  });

  it("an agent pause leaves a followed leader's rate alone", () => {
    useDawStore.setState({
      isPlaying: true,
      playbackRate: 2,
      followingClientId: "leader",
    });
    useDawStore
      .getState()
      .applyAgentSession(agentSession({ is_playing: false }));
    expect(useDawStore.getState().playbackRate).toBe(2);
  });

  it("beginAudition starts at 1x after a shuttle", () => {
    useDawStore.setState({
      isPlaying: true,
      playbackRate: 4,
      followingClientId: null,
    });
    useDawStore.getState().beginAudition({ playheadSec: 4, untilSec: 8 });
    expect(useDawStore.getState().playbackRate).toBe(1);
  });

  it("an agent seek while paused becomes the new start", () => {
    const s = () => useDawStore.getState();
    s().setPlayheadSec(10);
    s().togglePlaying();
    s().setPlayheadSec(20);
    s().togglePlaying();
    expect(s().playStartSec).toBe(10);
    s().applyAgentSession(
      agentSession({
        playhead_sec: 100,
        is_playing: false,
        last_role: "agent",
      }),
    );
    expect(s().playheadSec).toBe(100);
    expect(s().playStartSec).toBeNull();
    s().stopPlayback();
    expect(s().playheadSec).toBe(100);
  });

  it("an agent pause keeps the play start", () => {
    const s = () => useDawStore.getState();
    s().setPlayheadSec(10);
    s().togglePlaying();
    s().setPlayheadSec(25);
    s().applyAgentSession(
      agentSession({ playhead_sec: 26, is_playing: false, last_role: "agent" }),
    );
    expect(s().isPlaying).toBe(false);
    expect(s().playStartSec).toBe(10);
  });

  it("re-writing the same playhead while paused keeps the start", () => {
    const s = () => useDawStore.getState();
    s().setPlayheadSec(10);
    s().togglePlaying();
    s().setPlayheadSec(25);
    s().togglePlaying();
    s().setPlayheadSec(25);
    expect(s().playStartSec).toBe(10);
  });

  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    useDawStore.setState({ isPlaying: false });
  });

  afterEach(() => {
    resetServerClock();
  });

  it("hydrate resets follow identity and clock offset", () => {
    setServerClockOffsetForTests(12);
    useDawStore.setState({
      localClientId: "old",
      followingClientId: "peer",
      followDegraded: { tab: "pipeline" },
      transcriptScrollRequest: "transcript:turn:0",
      transcriptViewAnchor: "transcript:turn:3",
    });
    useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
    const s = useDawStore.getState();
    expect(s.localClientId).toBeNull();
    expect(currentServerClockOffsetMs()).toBe(0);
    expect(s.followingClientId).toBeNull();
    expect(s.followDegraded).toEqual({});
    expect(s.transcriptScrollRequest).toBeNull();
    expect(s.transcriptViewAnchor).toBeNull();
  });

  it("hydrate keeps the clock offset when the project path is unchanged", () => {
    setServerClockOffsetForTests(12);
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    expect(currentServerClockOffsetMs()).toBe(12);
  });

  it("keeps local client id when hydrating the same project path", () => {
    useDawStore.setState({ localClientId: "guest-tok-viewer-ab" });
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    expect(useDawStore.getState().localClientId).toBe("guest-tok-viewer-ab");
  });

  it("hydrate resets per-project transport status (#78)", () => {
    useDawStore.setState({
      playStartSec: 12,
      audioError: "Failed to load audio (premix)",
      isPlaying: true,
      playheadSec: 42,
      playbackRate: 1.25,
      viewerMute: { host: true },
      soloTracks: { guest: true },
      sessionRegion: { start_sec: 1, end_sec: 2 },
      lastAgentQuery: "play the intro",
      playUntilSec: 10,
      highlightStaleRender: true,
      renderPreviewBusy: true,
      renderPreviewManual: true,
      joinMutationInFlight: true,
    });
    useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
    const s = useDawStore.getState();
    expect(s.audioError).toBeNull();
    expect(s.isPlaying).toBe(false);
    expect(s.playheadSec).toBe(0);
    expect(s.playbackRate).toBe(1);
    expect(s.playStartSec).toBeNull();
    expect(s.viewerMute).toEqual({});
    expect(s.soloTracks).toEqual({});
    expect(s.sessionRegion).toBeNull();
    expect(s.lastAgentQuery).toBeNull();
    expect(s.playUntilSec).toBeNull();
    expect(s.highlightStaleRender).toBe(false);
    expect(s.renderPreviewBusy).toBe(false);
    expect(s.renderPreviewManual).toBe(false);
    expect(s.joinMutationInFlight).toBe(false);
  });

  it("marks a refresh as manual only while it is busy and asked for", () => {
    const store = useDawStore.getState();
    store.setRenderPreviewBusy(true);
    expect(useDawStore.getState().renderPreviewManual).toBe(false);
    store.setRenderPreviewBusy(true, true);
    expect(useDawStore.getState().renderPreviewManual).toBe(true);
    store.setRenderPreviewBusy(false, true);
    expect(useDawStore.getState().renderPreviewBusy).toBe(false);
    expect(useDawStore.getState().renderPreviewManual).toBe(false);
  });

  it("publishes a project switch as one consistent cross-slice snapshot", () => {
    useDawStore.setState({ isPlaying: true, followingClientId: "peer" });
    const seen: Array<[string, boolean, string | null]> = [];
    const unsubscribe = useDawStore.subscribe((state) => {
      seen.push([state.projectPath, state.isPlaying, state.followingClientId]);
    });
    useDawStore.getState().hydrate("/tmp/next.json", minimalProject());
    unsubscribe();
    expect(seen).toEqual([["/tmp/next.json", false, null]]);
  });

  it("keeps transport during same-path hydration and changes the epoch only on project switch", () => {
    const epoch = useDawStore.getState().projectEpoch;
    useDawStore.setState({
      audioError: "Failed to load audio (premix)",
      isPlaying: true,
      playheadSec: 42,
      playbackRate: 1.25,
      viewerMute: { host: true },
      renderPreviewBusy: true,
      chapterAddPending: true,
      joinMutationInFlight: true,
      jobFeedback: new Map([["b1", { kind: "known" }]]),
      spokenJobResultIds: ["b0"],
    });
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    const same = useDawStore.getState();
    expect(same.projectEpoch).toBe(epoch);
    expect(same.audioError).toBe("Failed to load audio (premix)");
    expect(same.isPlaying).toBe(true);
    expect(same.playheadSec).toBe(42);
    expect(same.playbackRate).toBe(1.25);
    expect(same.viewerMute).toEqual({ host: true });
    expect(same.renderPreviewBusy).toBe(true);
    expect(same.chapterAddPending).toBe(true);
    expect(same.joinMutationInFlight).toBe(true);
    expect(same.jobFeedback).toEqual(new Map([["b1", { kind: "known" }]]));
    expect(same.spokenJobResultIds).toEqual(["b0"]);

    same.hydrate("/tmp/other.json", minimalProject());
    expect(useDawStore.getState().projectEpoch).toBe(epoch + 1);
    expect(useDawStore.getState().chapterAddPending).toBe(false);
    expect(useDawStore.getState().joinMutationInFlight).toBe(false);
    expect(useDawStore.getState().jobFeedback).toEqual(new Map([]));
    expect(useDawStore.getState().spokenJobResultIds).toEqual([]);
  });

  it("beginAudition plays the range from its start until its end", () => {
    useDawStore.getState().beginAudition({ playheadSec: 1, untilSec: 3 });
    const s = useDawStore.getState();
    expect(s.isPlaying).toBe(true);
    expect(s.playheadSec).toBe(1);
    expect(s.playStartSec).toBe(1);
    expect(s.playUntilSec).toBe(3);
  });

  it("beginAudition leaves a followed editor alone and clears a source preview", () => {
    useDawStore.getState().beginSourcePreview({
      ownerId: "word",
      startSec: 1,
      endSec: 3,
      media: { kind: "rendered", url: "u" },
    });
    useDawStore.setState({ followingClientId: "remote-editor" });
    const gen = useDawStore.getState().sourcePreviewGeneration;
    useDawStore.getState().beginAudition({ playheadSec: 1, untilSec: 3 });
    const s = useDawStore.getState();
    expect(s.followingClientId).toBe("remote-editor");
    expect(s.sourcePreview).toBeNull();
    expect(s.sourcePreviewGeneration).toBe(gen + 1);
  });

  it("a transport seek during an audition clears the stop bound and keeps playing", async () => {
    registerDawCommands();
    useDawStore.setState({
      project: { ...minimalProject(), timeline_duration_sec: 60 },
    });
    useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 14 });
    await seekTransport(30, null);
    const s = useDawStore.getState();
    expect(s.playheadSec).toBe(30);
    expect(s.isPlaying).toBe(true);
    expect(s.playUntilSec).toBeNull();
  });

  it("playback ticks keep the audition stop bound", () => {
    useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 14 });
    useDawStore.getState().setPlayheadSec(11, "playback");
    expect(useDawStore.getState().playUntilSec).toBe(14);
  });

  it("a store playhead write with the default origin keeps the stop bound", () => {
    useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 14 });
    useDawStore.getState().setPlayheadSec(12);
    const s = useDawStore.getState();
    expect(s.playheadSec).toBe(12);
    expect(s.playUntilSec).toBe(14);
  });

  it("pausing an audition stops playback", () => {
    useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 14 });
    useDawStore.getState().setIsPlaying(false);
    expect(useDawStore.getState().isPlaying).toBe(false);
  });

  it("applyAgentSession replaces a local audition with the agent's region", () => {
    useDawStore.getState().beginAudition({ playheadSec: 1, untilSec: 3 });
    useDawStore.getState().applyAgentSession(agentSession());
    expect(useDawStore.getState().playUntilSec).toBe(8);
  });
});

describe("dawStore job result announcements", () => {
  it("markJobResultsSpoken settles pending results and keeps a bounded spoken list (#704)", () => {
    useDawStore.setState({
      jobFeedback: new Map([
        ["a", { kind: "known" }],
        ["b", { kind: "known" }],
      ]),
      spokenJobResultIds: [],
    });
    useDawStore.getState().markJobResultsSpoken(["a"]);
    expect(useDawStore.getState().jobFeedback).toEqual(
      new Map([["b", { kind: "known" }]]),
    );
    expect(useDawStore.getState().spokenJobResultIds).toEqual(["a"]);

    useDawStore
      .getState()
      .markJobResultsSpoken(
        Array.from({ length: SPOKEN_JOB_RESULT_LIMIT + 2 }, (_, i) => `j${i}`),
      );
    const spoken = useDawStore.getState().spokenJobResultIds;
    expect(spoken).toHaveLength(SPOKEN_JOB_RESULT_LIMIT);
    expect(spoken[0]).toBe("j2");
    expect(spoken).not.toContain("a");
  });
});

describe("dawStore clip multi-select", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate(
      "/tmp/ep.project.json",
      minimalProject({
        tracks: [
          {
            id: "host",
            label: "Host",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 10,
            fx_count: 0,
            stem_is_fresh: true,
          },
          {
            id: "guest",
            label: "Guest",
            role: "dialogue",
            speaker: null,
            gain_db: 0,
            muted: false,
            duration_sec: 10,
            fx_count: 0,
            stem_is_fresh: true,
          },
        ],
        clips: {
          clip_count: 2,
          tracks: {
            host: [
              {
                id: "c1",
                track_id: "host",
                source_start: 0,
                source_end: 2,
                timeline_start: 0,
                timeline_end: 2,
                fade_in_ms: 0,
                fade_out_ms: 0,
                join_in_mode: "fade",
                source_id: null,
                source_duration_sec: null,
                recording_key: null,
              },
            ],
            guest: [
              {
                id: "g1",
                track_id: "guest",
                source_start: 0,
                source_end: 2,
                timeline_start: 1,
                timeline_end: 3,
                fade_in_ms: 0,
                fade_out_ms: 0,
                join_in_mode: "fade",
                source_id: null,
                source_duration_sec: null,
                recording_key: null,
              },
            ],
          },
        },
      }),
    );
  });

  it("replaces the set on a plain click", () => {
    const s = useDawStore.getState();
    s.selectClip("c1", "host", undefined, null);
    s.selectClip("g1", "guest", undefined, null);
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual(["g1"]);
    expect(useDawStore.getState().selection).toEqual({
      kind: "clip",
      id: "g1",
      trackId: "guest",
    });
  });

  it("Shift-click adds without dropping the previous clip", () => {
    const s = useDawStore.getState();
    s.selectClip("c1", "host", undefined, null);
    s.selectClip("g1", "guest", { shift: true }, null);
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual([
      "c1",
      "g1",
    ]);
    expect(useDawStore.getState().selection?.kind).toBe("clip");
    expect(useDawStore.getState().selection).toMatchObject({ id: "g1" });
  });

  it("Mod-click toggles membership", () => {
    const s = useDawStore.getState();
    s.selectClip("c1", "host", undefined, null);
    s.selectClip("g1", "guest", { shift: true }, null);
    s.selectClip("c1", "host", { mod: true }, null);
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual(["g1"]);
    expect(useDawStore.getState().selection).toMatchObject({ id: "g1" });
  });

  it("clears the multi-set when selection leaves clips", () => {
    useDawStore.getState().selectClip("c1", "host", undefined, null);
    useDawStore
      .getState()
      .setSelection({ kind: "track", trackId: "host" }, null);
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual([]);
  });

  it("keeps the multi-set when the primary clip is already selected", () => {
    useDawStore.getState().selectClip("c1", "host", undefined, null);
    useDawStore.getState().selectClip("g1", "guest", { shift: true }, null);
    useDawStore.getState().setSelection(
      {
        kind: "clip",
        id: "c1",
        trackId: "host",
      },
      null,
    );
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual([
      "c1",
      "g1",
    ]);
  });

  it("asks both surfaces to reveal an adopted agent selection", () => {
    useDawStore.setState({ stage: "edit", linkedReveal: null });
    const before = useDawStore.getState().linkedReveal?.revision ?? 0;
    useDawStore.getState().applyAgentSession(
      agentSession({
        selection: { kind: "clip", id: "g1", track_id: "guest" },
        agent_selection_seq: 1,
      }),
    );
    const { linkedReveal, selection } = useDawStore.getState();
    expect(linkedReveal).toMatchObject({
      revision: before + 1,
      subject: "selection",
      shownOn: [],
      stage: "edit",
    });
    expect(linkedReveal?.selection).toBe(selection);
  });

  it("makes no reveal request when a selection is adopted from the person being followed", () => {
    useDawStore.setState({ linkedReveal: null });
    useDawStore
      .getState()
      .adoptRemoteSelection({ kind: "clip", id: "g1", trackId: "guest" });
    expect(useDawStore.getState().linkedReveal).toBeNull();
  });

  describe("a selection that arrives before its target", () => {
    const late = {
      kind: "pending",
      id: "late",
      track_id: "mira-voice",
    } as const;
    const withLate = () =>
      minimalProject({
        pending_edits: [pendingEditView({ id: "late" })],
      });

    beforeEach(() => {
      useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
      useDawStore.setState({ stage: "edit", linkedReveal: null });
    });

    it("keeps the agent's reveal with the pending selection and uses it on adoption", () => {
      useDawStore
        .getState()
        .applyAgentSession(
          agentSession({ selection: late, agent_selection_seq: 1 }),
        );
      expect(useDawStore.getState().pendingWireSelection).toEqual(late);
      expect(useDawStore.getState().pendingWireReveal).toEqual({ shownOn: [] });
      expect(useDawStore.getState().linkedReveal).toBeNull();
      useDawStore.getState().setProject(withLate());
      const {
        linkedReveal,
        selection,
        pendingWireSelection,
        pendingWireReveal,
      } = useDawStore.getState();
      expect(selection).toMatchObject({ kind: "pending", id: "late" });
      expect(linkedReveal).toMatchObject({
        subject: "selection",
        shownOn: [],
        stage: "edit",
      });
      expect(linkedReveal?.selection).toBe(selection);
      expect(pendingWireSelection).toBeNull();
      expect(pendingWireReveal).toBeNull();
    });

    it("makes no request when a followed person's selection is adopted late", () => {
      useDawStore.getState().adoptRemoteSelection(null, late);
      expect(useDawStore.getState().pendingWireSelection).toEqual(late);
      expect(useDawStore.getState().pendingWireReveal).toBeNull();
      useDawStore.getState().setProject(withLate());
      expect(useDawStore.getState().selection).toMatchObject({
        kind: "pending",
        id: "late",
      });
      expect(useDawStore.getState().linkedReveal).toBeNull();
    });

    it("drops the held reveal when the person selects something themselves first", () => {
      useDawStore
        .getState()
        .applyAgentSession(
          agentSession({ selection: late, agent_selection_seq: 1 }),
        );
      useDawStore.getState().setSelection(null, null);
      expect(useDawStore.getState().pendingWireSelection).toBeNull();
      expect(useDawStore.getState().pendingWireReveal).toBeNull();
    });
  });

  it("replaces the old clip highlight when an agent selection is adopted", () => {
    useDawStore.getState().selectClip("c1", "host", undefined, null);
    useDawStore.getState().applyAgentSession(
      agentSession({
        selection: { kind: "clip", id: "g1", track_id: "guest" },
        agent_selection_seq: 1,
      }),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "clip",
      id: "g1",
      trackId: "guest",
    });
    expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual(["g1"]);
  });
});

describe("dawStore follow presence", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    useDawStore.getState().setSessionClients(
      [
        sessionClient({
          client_id: "viewer-x",
          meta: { display_name: "Ada" },
        }),
      ],
      1,
    );
  });

  it("omits playhead and playing from viewer snapshot while following", () => {
    useDawStore.setState({ playheadSec: 9, isPlaying: true });
    const before = useDawStore.getState().buildViewerSnapshot();
    expect(before.playhead_sec).toBe(9);
    expect(before.is_playing).toBe(true);
    useDawStore.getState().startFollow("viewer-x");
    const snap = useDawStore.getState().buildViewerSnapshot();
    expect(snap.playhead_sec).toBeUndefined();
    expect(snap.is_playing).toBeUndefined();
    useDawStore.getState().stopFollow("local");
    expect(useDawStore.getState().followingClientId).toBeNull();
    expect(useDawStore.getState().playbackRate).toBe(1);
  });

  it.each([
    [
      "starting",
      () => useDawStore.getState().startFollow("viewer-x"),
      "Following",
    ],
    [
      "stopping",
      () => {
        useDawStore.getState().startFollow("viewer-x");
        useDawStore.getState().stopFollow("local");
      },
      "Stopped following",
    ],
    [
      "the leader leaving",
      () => {
        useDawStore.getState().startFollow("viewer-x");
        useDawStore.getState().stopFollow("left");
      },
      "Ada left",
    ],
  ])("speaks %s a follow without raising a toast", (_name, run, spoken) => {
    run();
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toContain(spoken);
  });

  it("guest setAuditionMode cannot leave Mix", () => {
    useDawStore
      .getState()
      .hydrate("/tmp/ep.project.json", minimalProject(), "view");
    useDawStore.getState().setAuditionMode("fx");
    expect(useDawStore.getState().auditionMode).toBe("mix");
    useDawStore.getState().setAuditionMode("raw");
    expect(useDawStore.getState().auditionMode).toBe("mix");
    useDawStore.getState().setAuditionMode("mix");
    expect(useDawStore.getState().auditionMode).toBe("mix");
  });

  it("setAuditionMode remembers the last non-original source", () => {
    const edited = () =>
      (useDawStore.getState() as unknown as { editedAudition: string })
        .editedAudition;
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    expect(edited()).toBe("mix");
    useDawStore.getState().setAuditionMode("fx");
    useDawStore.getState().setAuditionMode("raw");
    expect(useDawStore.getState().auditionMode).toBe("raw");
    expect(edited()).toBe("fx");
    useDawStore.getState().setAuditionMode("mix");
    expect(edited()).toBe("mix");
  });

  it("a guest's source and its B stay mix", () => {
    const edited = () =>
      (useDawStore.getState() as unknown as { editedAudition: string })
        .editedAudition;
    useDawStore
      .getState()
      .hydrate("/tmp/ep.project.json", minimalProject(), "edit");
    useDawStore.getState().setAuditionMode("fx");
    expect(edited()).toBe("mix");
    useDawStore.getState().setAuditionMode("raw");
    expect(useDawStore.getState().auditionMode).toBe("mix");
    expect(edited()).toBe("mix");
  });

  it("an agent presence apply of fx records it", () => {
    const edited = () =>
      (useDawStore.getState() as unknown as { editedAudition: string })
        .editedAudition;
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "agent",
        last_role: "agent",
        audition_mode: "fx",
      }),
    );
    expect(useDawStore.getState().auditionMode).toBe("fx");
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "agent",
        last_role: "agent",
        audition_mode: "raw",
      }),
    );
    expect(useDawStore.getState().auditionMode).toBe("raw");
    expect(edited()).toBe("fx");
  });

  it("host still applies remote audition and monitor maps", () => {
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "viewer",
        last_role: "viewer",
        audition_mode: "fx",
        viewer_mute: { host: true },
        solo_tracks: { guest: true },
      }),
    );
    const s = useDawStore.getState();
    expect(s.auditionMode).toBe("fx");
    expect(s.viewerMute).toEqual({ host: true });
    expect(s.soloTracks).toEqual({ guest: true });
  });

  it.each(["view", "edit"] as const)(
    "guest %s keeps Mix when a session snapshot is FX",
    (guestMode) => {
      useDawStore
        .getState()
        .hydrate("/tmp/ep.project.json", minimalProject(), guestMode);
      useDawStore.setState({
        auditionMode: "fx",
        viewerMute: { guest: true },
        soloTracks: { guest: true },
      });
      useDawStore.getState().applyAgentSession(
        agentSession({
          origin: "viewer",
          last_role: "viewer",
          audition_mode: "fx",
          viewer_mute: { host: true },
          solo_tracks: { guest: true },
        }),
      );
      const echo = useDawStore.getState();
      expect(echo.auditionMode).toBe("mix");
      expect(echo.viewerMute).toEqual({ guest: true });
      expect(echo.soloTracks).toEqual({ guest: true });

      useDawStore.getState().applyAgentSession(
        agentSession({
          origin: "agent",
          last_role: "agent",
          audition_mode: "raw",
          viewer_mute: { host: true },
          solo_tracks: { guest: true },
        }),
      );
      const agent = useDawStore.getState();
      expect(agent.auditionMode).toBe("mix");
      expect(agent.viewerMute).toEqual({ guest: true });
      expect(agent.soloTracks).toEqual({ guest: true });
    },
  );

  it.each(["view", "edit"] as const)(
    "guest %s keeps its own selection when a session snapshot carries a host selection",
    (guestMode) => {
      useDawStore
        .getState()
        .hydrate("/tmp/ep.project.json", twoTrackProject(), guestMode);
      useDawStore
        .getState()
        .setSelection({ kind: "envelope", trackId: "host" }, null);
      useDawStore.getState().applyAgentSession(
        agentSession({
          origin: "viewer",
          last_role: "viewer",
          selection: { kind: "pending", id: "cut_1", track_id: "host" },
        }),
      );
      expect(useDawStore.getState().selection).toEqual({
        kind: "envelope",
        trackId: "host",
      });

      useDawStore.getState().applyAgentSession(
        agentSession({
          origin: "agent",
          last_role: "agent",
          selection: { kind: "track", track_id: "guest" },
          agent_selection_seq: 1,
        }),
      );
      expect(useDawStore.getState().selection).toEqual({
        kind: "track",
        trackId: "guest",
      });
    },
  );

  it("a host tab keeps its own selection when another host tab selects", () => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    useDawStore
      .getState()
      .setSelection({ kind: "envelope", trackId: "host" }, null);
    const revision = useDawStore.getState().remoteSelectionRevision;
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "viewer",
        last_role: "viewer",
        selection: { kind: "pending", id: "cut_1", track_id: "host" },
      }),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "envelope",
      trackId: "host",
    });
    expect(useDawStore.getState().remoteSelectionRevision).toBe(revision);
  });

  it("a host tab with nothing selected stays empty when another host tab selects", () => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    useDawStore.getState().setSelection(null, null);
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "viewer",
        last_role: "viewer",
        selection: { kind: "track", track_id: "guest" },
      }),
    );
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().pendingWireSelection).toBeNull();
  });
});

describe("lane height preference", () => {
  afterEach(() => {
    useDawStore.setState({
      laneHeightMode: "fixed",
      laneHeightPx: 104,
      drawnLaneHeightPx: null,
    });
    localStorage.removeItem(LANE_HEIGHT_STORAGE_KEY);
  });

  it("defaults to fit with 104 as the fixed fallback", () => {
    expect(useDawStore.getInitialState().laneHeightMode).toBe("fit");
    expect(useDawStore.getInitialState().laneHeightPx).toBe(104);
  });

  it("toggles to fit and persists, then back to fixed with px unchanged", () => {
    useDawStore.getState().toggleFitTracksHeight();
    expect(useDawStore.getState().laneHeightMode).toBe("fit");
    expect(
      JSON.parse(localStorage.getItem(LANE_HEIGHT_STORAGE_KEY) ?? "{}"),
    ).toEqual({
      mode: "fit",
      px: 104,
    });

    useDawStore.getState().toggleFitTracksHeight();
    expect(useDawStore.getState().laneHeightMode).toBe("fixed");
    expect(useDawStore.getState().laneHeightPx).toBe(104);
  });

  it("stepLaneHeight from fit switches to fixed and steps up", () => {
    useDawStore.getState().toggleFitTracksHeight();
    useDawStore.getState().stepLaneHeight("up");
    const state = useDawStore.getState();
    expect(state.laneHeightMode).toBe("fixed");
    expect(state.laneHeightPx).toBe(144);
    expect(
      JSON.parse(localStorage.getItem(LANE_HEIGHT_STORAGE_KEY) ?? "{}"),
    ).toEqual({
      mode: "fixed",
      px: 144,
    });
  });

  it("stepLaneHeight down twice from 144 lands at 72", () => {
    useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 144 });
    useDawStore.getState().stepLaneHeight("down");
    useDawStore.getState().stepLaneHeight("down");
    expect(useDawStore.getState().laneHeightPx).toBe(72);
  });

  it("hydrate does not reset the lane height preference", () => {
    useDawStore.getState().toggleFitTracksHeight();
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    expect(useDawStore.getState().laneHeightMode).toBe("fit");
  });

  it("stepLaneHeight from fit steps from the drawn height", () => {
    useDawStore.setState({
      laneHeightMode: "fit",
      laneHeightPx: 104,
      drawnLaneHeightPx: 240,
    });
    useDawStore.getState().stepLaneHeight("up");
    const state = useDawStore.getState();
    expect(state.laneHeightMode).toBe("fixed");
    expect(state.laneHeightPx).toBe(240);
    expect(
      JSON.parse(localStorage.getItem(LANE_HEIGHT_STORAGE_KEY) ?? "{}"),
    ).toEqual({
      mode: "fixed",
      px: 240,
    });
  });

  it("setDrawnLaneHeightPx updates the field", () => {
    useDawStore.getState().setDrawnLaneHeightPx(150);
    expect(useDawStore.getState().drawnLaneHeightPx).toBe(150);
    useDawStore.getState().setDrawnLaneHeightPx(null);
    expect(useDawStore.getState().drawnLaneHeightPx).toBeNull();
  });
});

describe("dawStore transcript inline edit", () => {
  afterEach(() =>
    useDawStore.setState({
      transcriptInlineEditFailure: null,
    }),
  );

  it("starts with no failure", () => {
    const initial = useDawStore.getInitialState();
    expect(initial.transcriptInlineEditFailure).toBeNull();
  });

  it("reflects setter calls in getState()", () => {
    const failure = {
      projectPath: "/tmp/ep",
      trackId: "host",
      wordIndex: 0,
      originalText: "hello",
      message: "m",
    };
    useDawStore.getState().setTranscriptInlineEditFailure(failure);
    expect(useDawStore.getState().transcriptInlineEditFailure).toEqual(failure);
  });
});

describe("dawStore chapter add pending", () => {
  afterEach(() => useDawStore.setState({ chapterAddPending: false }));

  it("starts with no add in flight", () => {
    expect(useDawStore.getInitialState().chapterAddPending).toBe(false);
  });

  it("reflects setChapterAddPending in getState()", () => {
    useDawStore.getState().setChapterAddPending(true);
    expect(useDawStore.getState().chapterAddPending).toBe(true);
    useDawStore.getState().setChapterAddPending(false);
    expect(useDawStore.getState().chapterAddPending).toBe(false);
  });
});

const twoTrackProject = () =>
  minimalProject({
    tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
    pending_edits: [pendingEditView({ id: "cut_1", track_id: "host" })],
  });

it("keeps the local envelope workspace when a viewer echoes its track projection, and an agent selection still moves it", () => {
  useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
  const store = useDawStore.getState();
  store.setSelection({ kind: "envelope", trackId: "host" }, null);
  store.applyAgentSession(
    agentSession({
      origin: "viewer",
      last_role: "viewer",
      selection: { kind: "track", track_id: "host" },
    }),
  );
  expect(useDawStore.getState().selection).toEqual({
    kind: "envelope",
    trackId: "host",
  });
  store.applyAgentSession(
    agentSession({
      origin: "agent",
      last_role: "agent",
      selection: { kind: "track", track_id: "guest" },
      agent_selection_seq: 1,
    }),
  );
  expect(useDawStore.getState().selection).toEqual({
    kind: "track",
    trackId: "guest",
  });
});

it("clears a stored selection whose edit is gone instead of adopting it", () => {
  useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
  useDawStore.getState().setSelection({ kind: "track", trackId: "host" }, null);
  useDawStore.getState().applyAgentSession(
    agentSession({
      origin: "agent",
      last_role: "agent",
      selection: { kind: "pending", id: "cut_gone", track_id: "host" },
      agent_selection_seq: 1,
    }),
  );
  expect(useDawStore.getState().selection).toBeNull();
});

it("a share guest keeps its own selection when another viewer selects", () => {
  useDawStore
    .getState()
    .hydrate("share:tok", twoTrackProject(), "comment", ["view", "comment"]);
  useDawStore.getState().applyAgentSession(
    agentSession({
      origin: "viewer",
      last_role: "viewer",
      selection: { kind: "pending", id: "cut_1", track_id: "host" },
    }),
  );
  expect(useDawStore.getState().selection).toBeNull();
});

describe("remote selection revision", () => {
  const revision = () => useDawStore.getState().remoteSelectionRevision;
  const peerSelects = () =>
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "agent",
        last_role: "agent",
        selection: { kind: "track", track_id: "host" },
        agent_selection_seq: 1,
      }),
    );

  beforeEach(() => {
    useDawStore.setState({ guestMode: null, shareCapabilities: null });
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
  });

  it("moves with a selection a peer or the agent sends, never with the person's own", () => {
    const before = revision();
    useDawStore
      .getState()
      .setSelection({ kind: "track", trackId: "host" }, null);
    expect(revision()).toBe(before);
    useDawStore.getState().setSelection(null, null);
    peerSelects();
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "host",
    });
    expect(revision()).toBe(before + 1);
  });

  it("moves with a selection adopted while following and one that resolves late", () => {
    const before = revision();
    useDawStore
      .getState()
      .adoptRemoteSelection({ kind: "track", trackId: "host" });
    expect(revision()).toBe(before + 1);
    useDawStore.setState({
      selection: null,
      pendingWireSelection: { kind: "track", track_id: "host" },
    });
    useDawStore.setState({ project: twoTrackProject() });
    expect(useDawStore.getState().selection).toMatchObject({ kind: "track" });
    expect(revision()).toBe(before + 2);
  });
});

describe("an agent selection applies once", () => {
  const selecting = (track_id: string, seq: number) =>
    agentSession({
      server_seq: seq,
      last_command_id: `c${seq}`,
      selection: { kind: "track", track_id },
      agent_selection_seq: seq,
    });
  const unrelated = (
    seq: number,
    selection: SessionState["selection"],
    selectedAt: number,
  ) =>
    agentSession({
      server_seq: seq,
      last_command_id: `c${seq}`,
      selection,
      agent_selection_seq: selectedAt,
    });

  beforeEach(() => {
    useDawStore.setState({ guestMode: null, shareCapabilities: null });
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
  });

  it("an agent SetPlaying after the agent selected A leaves the person's B selected", () => {
    const store = useDawStore.getState();
    store.applyAgentSession(selecting("host", 1));
    expect(useDawStore.getState().selection).toMatchObject({ trackId: "host" });
    store.setSelection({ kind: "track", trackId: "guest" }, null);
    const revision = useDawStore.getState().remoteSelectionRevision;
    store.applyAgentSession(
      unrelated(2, { kind: "track", track_id: "host" }, 1),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "guest",
    });
    expect(useDawStore.getState().remoteSelectionRevision).toBe(revision);
  });

  it("a new agent SetSelection still applies", () => {
    const store = useDawStore.getState();
    store.applyAgentSession(selecting("host", 1));
    store.setSelection({ kind: "track", trackId: "guest" }, null);
    store.applyAgentSession(selecting("host", 3));
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "host",
    });
  });

  it("restores the agent selection on reload only while it is still the latest", () => {
    useDawStore.getState().applyAgentSession(selecting("guest", 4));
    expect(useDawStore.getState().selection).toMatchObject({
      trackId: "guest",
    });
    useDawStore.setState({ selection: null, lastAppliedAgentSelectionSeq: 0 });
    useDawStore.getState().applyAgentSession(
      agentSession({
        server_seq: 5,
        selection: { kind: "track", track_id: "host" },
        agent_selection_seq: 0,
      }),
    );
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("resolves a late-arriving agent selection once, then leaves the person's choice alone", () => {
    useDawStore.setState({
      project: null,
      projectPath: "/tmp/ep.project.json",
      selection: null,
      pendingWireSelection: null,
      lastAppliedAgentSelectionSeq: 0,
    });
    useDawStore.getState().applyAgentSession(selecting("host", 2));
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    expect(useDawStore.getState().selection).toMatchObject({ trackId: "host" });
    useDawStore
      .getState()
      .setSelection({ kind: "track", trackId: "guest" }, null);
    useDawStore
      .getState()
      .applyAgentSession(unrelated(3, { kind: "track", track_id: "host" }, 2));
    expect(useDawStore.getState().selection).toMatchObject({
      trackId: "guest",
    });
  });
});

describe("remote selection before its target is here", () => {
  const wire = { kind: "pending" as const, id: "cut_1", track_id: "host" };
  const reload = (partial: Partial<SessionState> = {}) =>
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "agent",
        last_role: "agent",
        agent_selection_seq: 1,
        ...partial,
      }),
    );

  beforeEach(() => {
    useDawStore.setState({
      project: null,
      projectPath: "",
      selection: null,
      pendingWireSelection: null,
      guestMode: null,
      shareCapabilities: null,
    });
  });

  it("restores a valid agent selection that arrived before the project loaded", () => {
    reload({ selection: wire });
    expect(useDawStore.getState().selection).toBeNull();
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    expect(useDawStore.getState().selection).toEqual({
      kind: "pending",
      id: "cut_1",
      trackId: "host",
    });
    expect(useDawStore.getState().pendingWireSelection).toBeNull();
  });

  it("never restores a viewer tab's selection that arrived before the project loaded", () => {
    reload({ origin: "viewer", last_role: "viewer", selection: wire });
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("drops a stale selection silently once the project is present", () => {
    reload({
      selection: { kind: "pending", id: "cut_gone", track_id: "host" },
    });
    useDawStore.getState().hydrate("/tmp/ep.project.json", twoTrackProject());
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("resolves a selection once its target reaches this client", () => {
    useDawStore
      .getState()
      .hydrate(
        "/tmp/ep.project.json",
        minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
      );
    reload({ selection: wire });
    expect(useDawStore.getState().selection).toBeNull();
    useDawStore.getState().setProject(twoTrackProject());
    expect(useDawStore.getState().selection).toEqual({
      kind: "pending",
      id: "cut_1",
      trackId: "host",
    });
  });

  it("does not revive a remote selection after the person chose their own", () => {
    const early = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
    });
    useDawStore.getState().hydrate("/tmp/ep.project.json", early);
    reload({ selection: wire });
    useDawStore
      .getState()
      .setSelection({ kind: "track", trackId: "guest" }, null);
    useDawStore.getState().setProject(twoTrackProject());
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "guest",
    });
  });

  it("never gives a share guest another viewer's selection that arrived early", () => {
    reload({ origin: "viewer", last_role: "viewer", selection: wire });
    useDawStore
      .getState()
      .hydrate("share:tok", twoTrackProject(), "comment", ["view", "comment"]);
    expect(useDawStore.getState().selection).toBeNull();
  });
});

describe("dawStore timeline follow flag", () => {
  const { setTimelineFollowPlayhead } = useDawStore.getState();

  afterEach(() => setTimelineFollowPlayhead(true));

  it("defaults true and flips with its setter", () => {
    expect(useDawStore.getInitialState().timelineFollowPlayhead).toBe(true);
    setTimelineFollowPlayhead(false);
    expect(useDawStore.getState().timelineFollowPlayhead).toBe(false);
    setTimelineFollowPlayhead(true);
    expect(useDawStore.getState().timelineFollowPlayhead).toBe(true);
  });

  it("does not notify subscribers when the setter repeats the current value", () => {
    setTimelineFollowPlayhead(true);
    const listener = vi.fn();
    const off = useDawStore.subscribe(listener);
    setTimelineFollowPlayhead(true);
    off();
    expect(listener).not.toHaveBeenCalled();
  });

  it("is on again after a project switch, not after a reload of the same project", () => {
    useDawStore.getState().hydrate("/tmp/a.json", minimalProject());
    setTimelineFollowPlayhead(false);
    useDawStore.getState().hydrate("/tmp/a.json", minimalProject());
    expect(useDawStore.getState().timelineFollowPlayhead).toBe(false);
    useDawStore.getState().hydrate("/tmp/b.json", minimalProject());
    expect(useDawStore.getState().timelineFollowPlayhead).toBe(true);
  });
});

describe("ruler covered labels", () => {
  it("keeps the held set, and notifies nobody, when the new one has the same members", () => {
    const store = useDawStore.getState();
    store.setRulerCovered(new Set(["1", "2"]));
    const held = useDawStore.getState().rulerCovered;
    let notified = 0;
    const off = useDawStore.subscribe(() => notified++);
    useDawStore.getState().setRulerCovered(new Set(["2", "1"]));
    expect(useDawStore.getState().rulerCovered).toBe(held);
    expect(notified).toBe(0);
    useDawStore.getState().setRulerCovered(new Set(["1", "3"]));
    expect([...useDawStore.getState().rulerCovered]).toEqual(["1", "3"]);
    useDawStore.getState().setRulerCovered(new Set(["1"]));
    expect(notified).toBe(2);
    off();
    useDawStore.getState().setRulerCovered(new Set());
  });
});

describe("dawStore frozenReview", () => {
  it("starts false and hydrate leaves a host false", () => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", null);
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("keeps playheadSec finite when an agent snapshot strips playhead_sec", () => {
    useDawStore.getState().hydrate("share:tok", minimalProject());
    useDawStore.getState().setPlayheadSec(14);
    useDawStore.getState().applyAgentSession(
      agentSession({
        origin: "agent",
        last_role: "agent",
        playhead_sec: null as unknown as number,
      }),
    );
    expect(useDawStore.getState().playheadSec).toBe(14);
  });
});
