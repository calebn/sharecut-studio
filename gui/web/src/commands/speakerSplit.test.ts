import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mergeSpeakerLaneCommand } from "../api/documentTrackEdits";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { buildCommandContext, evaluateWhen } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api/documentTrackEdits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/documentTrackEdits")>()),
  mergeSpeakerLaneCommand: vi.fn(),
}));

const HEAD = "h2";
const PATH = "/tmp/ep/episode.sharecut";

function load(...tracks: Parameters<typeof sampleTrack>[0][]) {
  useDawStore
    .getState()
    .hydrate(
      PATH,
      minimalProject({ tracks: tracks.map((t) => sampleTrack(t)) }),
    );
}

describe("track.splitSpeakers", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({ prepareFocusTrackId: null, selection: null });
  });

  afterEach(() => {
    clearRegisteredCommands();
  });

  it("opens Prepare at the split prompt for the track named in its args", async () => {
    load({ id: "room", media_path: "raw/room.wav" });
    expect(
      await execute(
        "track.splitSpeakers",
        { trackId: "room" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "ok" });
    expect(useDawStore.getState().prepareFocusTrackId).toBe("room");
    expect(useDawStore.getState().stage).toBe("prepare");
  });

  it("falls back to the track the inspector shows", async () => {
    load({ id: "room", media_path: "raw/room.wav" });
    useDawStore.setState({ selection: { kind: "track", trackId: "room" } });
    expect(
      await execute("track.splitSpeakers", {}, { skipWhen: true }),
    ).toEqual({
      status: "ok",
    });
    expect(useDawStore.getState().prepareFocusTrackId).toBe("room");
  });

  it.each([
    [{ id: "room", media_path: null }, "Import this track's audio first"],
    [
      { id: "room", media_path: "raw/room.wav", speaker_split_id: "split_1" },
      "This track is already split by speaker. Merge its speaker tracks or undo the split to split it again.",
    ],
  ])("refuses a track that cannot be split: %#", async (track, reason) => {
    load(track);
    expect(
      await execute(
        "track.splitSpeakers",
        { trackId: "room" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "disabled", reason });
    expect(useDawStore.getState().prepareFocusTrackId).toBeNull();
  });

  it("refuses without a track", async () => {
    load({ id: "room", media_path: "raw/room.wav" });
    expect(
      await execute("track.splitSpeakers", {}, { skipWhen: true }),
    ).toEqual({
      status: "disabled",
      reason: "Select a track to split",
    });
  });

  it("is offered in the palette only for a splittable inspector track", () => {
    load({ id: "room", media_path: "raw/room.wav" });
    expect(evaluateWhen("canSplitSpeakers", buildCommandContext())).toEqual({
      ok: false,
      reason: "Select a track to split",
    });
    useDawStore.setState({ selection: { kind: "track", trackId: "room" } });
    expect(evaluateWhen("canSplitSpeakers", buildCommandContext())).toEqual({
      ok: true,
    });
  });
});

describe("track.mergeLane", () => {
  const LANES = [
    { id: "room", speaker: "Ana", speaker_split_id: "s" },
    { id: "room_3", speaker: "Speaker 3", speaker_split_id: "s" },
    { id: "guest", speaker: "Cleo", speaker_split_id: null },
  ];
  const merge = (args: Record<string, unknown>) =>
    execute("track.mergeLane", args, { skipWhen: true });

  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(mergeSpeakerLaneCommand).mockReset();
    vi.mocked(mergeSpeakerLaneCommand).mockResolvedValue({
      history_head_id: HEAD,
    });
    load(...LANES);
  });

  afterEach(() => {
    clearRegisteredCommands();
    vi.restoreAllMocks();
  });

  it("merges one track into the other and offers Undo by both names", async () => {
    expect(await merge({ trackId: "room_3", intoTrackId: "room" })).toEqual({
      status: "ok",
    });
    expect(mergeSpeakerLaneCommand).toHaveBeenCalledWith(
      PATH,
      "room_3",
      "room",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Merged Speaker 3 into Ana",
      undo: HEAD,
    });
  });

  it("says why the host's computer refused", async () => {
    const reason = "Ana is muted and Speaker 3 is not.";
    vi.mocked(mergeSpeakerLaneCommand).mockRejectedValue(new Error(reason));
    expect(await merge({ trackId: "room_3", intoTrackId: "room" })).toEqual({
      status: "disabled",
      reason,
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      `Merge failed: ${reason}`,
    );
  });

  it("takes only two tracks of one split", async () => {
    for (const args of [
      { trackId: "room_3", intoTrackId: "guest" },
      { trackId: "room_3", intoTrackId: "room_3" },
      { trackId: "gone", intoTrackId: "room" },
    ])
      expect((await merge(args)).status).toBe("disabled");
    expect(mergeSpeakerLaneCommand).not.toHaveBeenCalled();
  });
});
