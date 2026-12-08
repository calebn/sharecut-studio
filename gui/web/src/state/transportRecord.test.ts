import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { SessionState } from "../types/session";
import { useDawStore } from "./dawStore";
import { transportAvailability } from "./transportAvailability";
import { episodeTransportBlocked } from "./transportSlice";

const s = () => useDawStore.getState();
const REASON = "Record has no player.";
const request = {
  ownerId: "wordbar",
  media: {
    kind: "raw" as const,
    trackId: "t",
    sourceId: "s",
    cacheKey: "k",
  },
  startSec: 1,
  endSec: 2,
};

function agentSession(isPlaying: boolean, serverSeq: number): SessionState {
  return {
    version: 1,
    server_seq: serverSeq,
    origin: "agent",
    last_role: "agent",
    updated_at_ns: 0,
    last_command_id: "c9",
    playhead_sec: 12,
    is_playing: isPlaying,
    audition_mode: "mix",
    region: { start_sec: 4, end_sec: 8 },
    source: null,
    track_id: null,
    query: "q",
    match_index: null,
    selection: null,
    viewer_mute: {},
    solo_tracks: {},
  } as SessionState;
}

const realStopFollow = useDawStore.getState().stopFollow;

afterEach(() => {
  useDawStore.setState({ stopFollow: realStopFollow });
});

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  s().hydrate(
    "/tmp/record-transport",
    minimalProject({ tracks: [sampleTrack()] }),
  );
  useDawStore.setState({ stage: "record", isPlaying: false, playheadSec: 5 });
});

describe("episode transport on Record", () => {
  it("is blocked on Record only", () => {
    expect(episodeTransportBlocked({ stage: "record" })).toBe(true);
    expect(episodeTransportBlocked({ stage: "edit" })).toBe(false);
  });

  it("setIsPlaying(true) is a no-op, setIsPlaying(false) still works", () => {
    const generation = s().sourcePreviewGeneration;
    s().setIsPlaying(true);
    expect(s().isPlaying).toBe(false);
    expect(s().sourcePreviewGeneration).toBe(generation);
    useDawStore.setState({ isPlaying: true });
    s().setIsPlaying(false);
    expect(s().isPlaying).toBe(false);
  });

  it("togglePlaying will not turn playing on", () => {
    s().togglePlaying();
    expect(s().isPlaying).toBe(false);
  });

  it("beginAudition is a no-op", () => {
    s().beginAudition({ playheadSec: 2, untilSec: 4 });
    expect(s().isPlaying).toBe(false);
    expect(s().playheadSec).toBe(5);
    expect(s().playUntilSec).toBeNull();
  });

  it("beginSourcePreview is a no-op and does not end follow", () => {
    const stopFollow = vi.fn();
    useDawStore.setState({ stopFollow } as never);
    s().beginSourcePreview(request);
    expect(s().sourcePreview).toBeNull();
    expect(stopFollow).not.toHaveBeenCalled();
  });

  it("every start works again off Record", () => {
    useDawStore.setState({ stage: "edit" });
    s().setIsPlaying(true);
    expect(s().isPlaying).toBe(true);
    s().setIsPlaying(false);
    s().beginSourcePreview(request);
    expect(s().sourcePreview).not.toBeNull();
  });

  it("an agent play writes isPlaying false but still advances the revision", () => {
    s().applyAgentSession(agentSession(true, 41));
    expect(s().isPlaying).toBe(false);
    expect(s().playUntilSec).toBeNull();
    expect(s().lastAppliedRevision).toBe(41);
    expect(s().playheadSec).toBe(12);
  });

  it("refuses to start following on Record, by the command and by the store", async () => {
    expect(await execute("presence.follow", { clientId: "leader" })).toEqual({
      status: "disabled",
      reason: "Leave Record to follow.",
    });
    expect(s().followingClientId).toBeNull();
    s().startFollow("leader");
    expect(s().followingClientId).toBeNull();
    expect(s().statusAnnouncement).toBe("Leave Record to follow.");
    useDawStore.setState({ stage: "edit" });
    s().setSessionClients([{ client_id: "leader", role: "viewer" }], 1);
    expect(await execute("presence.follow", { clientId: "leader" })).toEqual({
      status: "ok",
    });
    expect(s().followingClientId).toBe("leader");
  });

  it("an agent play off Record still plays", () => {
    useDawStore.setState({ stage: "edit" });
    s().applyAgentSession(agentSession(true, 42));
    expect(s().isPlaying).toBe(true);
  });

  it("reports why Play and Stop are unavailable", () => {
    expect(transportAvailability(s())).toEqual({
      togglePlay: REASON,
      stop: REASON,
    });
    useDawStore.setState({ stage: "edit" });
    expect(transportAvailability(s()).togglePlay).toBeUndefined();
  });

  it.each([
    "transport.togglePlay",
    "transport.shuttleForward",
    "transport.stop",
  ])("%s is disabled with the reason and starts nothing", async (id) => {
    expect(await execute(id)).toEqual({ status: "disabled", reason: REASON });
    expect(s().isPlaying).toBe(false);
  });
});
