import { beforeEach, expect, it } from "vitest";
import { baselineFromSnapshot } from "../session/dedupe";
import {
  startSoloSpanPreview,
  stopSoloSpanPreview,
} from "../stages/prepare/soloSpanPreview";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { SessionState } from "../types/session";
import { useDawStore } from "./dawStore";

const s = () => useDawStore.getState();
const hearing = () => ({
  mode: s().auditionMode,
  edited: s().editedAudition,
  mute: s().viewerMute,
  solo: s().soloTracks,
});
const MINE = {
  mode: "mix",
  edited: "mix",
  mute: { host: true },
  solo: { ann: true },
} as const;

/** The session as the server has it, with the person's own listening published. */
function session(partial: Partial<SessionState>): SessionState {
  return {
    version: 3,
    server_seq: 7,
    origin: "agent",
    last_role: "agent",
    updated_at_ns: 0,
    last_command_id: `c${partial.server_seq ?? 7}`,
    playhead_sec: 4,
    is_playing: true,
    audition_mode: MINE.mode,
    region: { start_sec: 4, end_sec: 8 },
    source: null,
    track_id: null,
    query: null,
    match_index: null,
    selection: null,
    viewer_mute: MINE.mute,
    solo_tracks: MINE.solo,
    tier: null,
    dry_run: true,
    ...partial,
  };
}
const audition = (seq = 7, mode: "fx" | "raw" = "fx") =>
  session({
    server_seq: seq,
    agent_audition: { seq, track_id: "guest", audition_mode: mode },
  });

beforeEach(() => {
  s().hydrate(
    "/tmp/audition.project.json",
    minimalProject({
      tracks: ["host", "ann", "guest"].map((id) => sampleTrack({ id })),
    }),
  );
  useDawStore.setState({
    stage: "edit",
    guestMode: null,
    isPlaying: false,
    playUntilSec: null,
    agentAudition: null,
    lastAppliedAgentAuditionSeq: 0,
    auditionMode: MINE.mode,
    editedAudition: MINE.edited,
    viewerMute: MINE.mute,
    soloTracks: MINE.solo,
    statusAnnouncement: "",
  });
});

it.each([
  ["it stops or ends", () => s().setIsPlaying(false)],
  ["the person presses Stop", () => s().stopPlayback()],
  [
    "the person plays something else",
    () => s().beginAudition({ playheadSec: 1, untilSec: 2 }),
  ],
  [
    "the assistant plays through the speakers",
    () =>
      s().applyAgentSession(
        session({ server_seq: 8, is_playing: false, agent_audition: null }),
      ),
  ],
])(
  "an assistant's play solos its track until %s, and is never published",
  (_, end) => {
    s().applyAgentSession(audition());
    expect(hearing()).toEqual({
      mode: "fx",
      edited: "fx",
      mute: {},
      solo: { guest: true },
    });
    expect(s().buildViewerSnapshot()).toMatchObject({
      audition_mode: "mix",
      viewer_mute: MINE.mute,
      solo_tracks: MINE.solo,
    });
    end();
    expect(hearing()).toEqual(MINE);
    expect(s().agentAudition).toBeNull();
  },
);

it("goes on when another tab repeats the person's own listening, and on a seek", () => {
  s().applyAgentSession(audition());
  s().applyAgentSession(
    session({ server_seq: 8, origin: "viewer", last_role: "viewer" }),
  );
  s().applyAgentSession({ ...audition(), server_seq: 9, playhead_sec: 5 });
  expect(s().soloTracks).toEqual({ guest: true });
  s().setIsPlaying(false);
  expect(hearing()).toEqual(MINE);
});

it("a second play in a row still gives back what the person had first", () => {
  s().applyAgentSession(audition());
  s().applyAgentSession(audition(8, "raw"));
  expect(s().auditionMode).toBe("raw");
  s().setIsPlaying(false);
  expect(hearing()).toEqual(MINE);
});

it("a solo the person changes meanwhile stays, here or in another tab", () => {
  s().applyAgentSession(audition());
  s().setSoloMap({ host: true });
  s().setIsPlaying(false);
  expect(hearing()).toEqual({ ...MINE, solo: { host: true } });

  s().applyAgentSession(audition(8));
  s().applyAgentSession(
    session({
      server_seq: 9,
      origin: "viewer",
      last_role: "viewer",
      solo_tracks: { ann: true, host: true },
    }),
  );
  expect(s().soloTracks).toEqual({ ann: true, host: true });
  s().setIsPlaying(false);
  expect(s().soloTracks).toEqual({ ann: true, host: true });
});

it("a solo preview in Prepare gives back the person's solo, not the assistant's", () => {
  s().applyAgentSession(audition());
  const started = startSoloSpanPreview({
    trackId: "host",
    start: 0,
    end: 1,
    onStop: () => {},
  });
  expect(started.status).toBe("ok");
  expect(s().soloTracks).toEqual({ host: true });
  stopSoloSpanPreview(null);
  expect(s().soloTracks).toEqual(MINE.solo);
});

it("a page that loads during a play shows its range and solos nothing", () => {
  const { apply, state } = baselineFromSnapshot(audition(), {
    serverSeq: 0,
    commandId: null,
  });
  expect(apply).toBe(true);
  s().applyAgentSession(state);
  expect(s().sessionRegion).toEqual({ start_sec: 4, end_sec: 8 });
  expect(s().isPlaying).toBe(false);
  expect(hearing()).toEqual(MINE);
});

it("says that the track is muted in the mix when that keeps the play silent", () => {
  s().applyAgentSession(audition());
  expect(s().statusAnnouncement).toBe("");
  useDawStore.setState({
    project: minimalProject({
      tracks: [sampleTrack({ id: "guest", label: "Guest", muted: true })],
    }),
  });
  s().applyAgentSession(audition(8));
  expect(s().statusAnnouncement).toBe(
    "Your assistant is playing Guest, which is muted in the mix. Unmute it to hear it.",
  );
});
