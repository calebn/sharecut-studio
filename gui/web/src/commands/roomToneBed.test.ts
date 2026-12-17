import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  extractRoomToneBedCommand: vi.fn(),
  clearExtractedRoomToneBedCommand: vi.fn(),
  replaceRoomToneBedCommand: vi.fn(),
  keepRoomToneBedCommand: vi.fn(),
}));

const HEAD = "h1" as HistoryEntryId;

function load(track: Parameters<typeof sampleTrack>[0], path = "/tmp/ep.json") {
  useDawStore
    .getState()
    .hydrate(path, minimalProject({ tracks: [sampleTrack(track)] }));
}

function toastText(): string | undefined {
  return useDawStore.getState().feedbackToast?.message;
}

describe("room tone commands", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(api.extractRoomToneBedCommand).mockReset();
    vi.mocked(api.clearExtractedRoomToneBedCommand).mockReset();
    vi.mocked(api.replaceRoomToneBedCommand).mockReset();
    vi.mocked(api.keepRoomToneBedCommand).mockReset();
    useDawStore.setState({ selection: null, feedbackToast: null });
  });

  it("extracts for the track in its args and offers Undo", async () => {
    load({ id: "host", label: "Host" });
    vi.mocked(api.extractRoomToneBedCommand).mockResolvedValue({
      done: true,
      historyHead: HEAD,
    });
    expect(
      await execute(
        "track.extractRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "ok" });
    expect(api.extractRoomToneBedCommand).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "host",
    );
    expect(toastText()).toBe("Cut room tone from Host");
    expect(useDawStore.getState().feedbackToast?.undo).toBe(HEAD);
  });

  it("falls back to the track the inspector shows", async () => {
    load({ id: "host" });
    useDawStore.setState({ selection: { kind: "track", trackId: "host" } });
    vi.mocked(api.clearExtractedRoomToneBedCommand).mockResolvedValue({
      done: true,
      historyHead: HEAD,
    });
    await execute("track.clearRoomTone", {}, { skipWhen: true });
    expect(api.clearExtractedRoomToneBedCommand).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "host",
    );
    expect(toastText()).toBe("Removed room tone from host");
    expect(useDawStore.getState().feedbackToast?.undo).toBe(HEAD);
  });

  it.each([
    ["no_quiet_run", "Host has no stretch quiet enough to use"],
    ["has_bed", "Host already has a room tone that was recorded or assigned"],
    ["already_extracted", "Host already has a room tone cut from this audio"],
    ["missing_track", "Host is no longer in this project"],
    ["missing_file", "Host has an audio file that could not be found"],
    [
      "source_changed",
      "Host had its audio change while room tone was being cut, so try again",
    ],
    [
      "bed_changed",
      "Host has a room tone file that changed on disk, so it was left alone",
    ],
    ["unreadable_file", "Host has audio that could not be read, so try again"],
    [
      "unsafe_path",
      "Host has no room tone yet because the project folder links outside the project",
    ],
    [
      "access_denied",
      "Host has no room tone yet because the project folder is not writable",
    ],
    ["disk_full", "Host has no room tone yet because the disk is full"],
    [
      "gated_live",
      "Host is still being recorded, so try again when it has finished",
    ],
  ])(
    "says in plain words why an extract did nothing: %s",
    async (reason, text) => {
      load({ id: "host", label: "Host" });
      vi.mocked(api.extractRoomToneBedCommand).mockResolvedValue({
        done: false,
        reason,
      });
      expect(
        await execute(
          "track.extractRoomTone",
          { trackId: "host" },
          { skipWhen: true },
        ),
      ).toEqual({ status: "disabled", reason: text, told: true });
      expect(toastText()).toBe(text);
      expect(useDawStore.getState().feedbackToast?.undo ?? null).toBeNull();
    },
  );

  it("tells a failed send as an error and sends nothing twice at once", async () => {
    load({ id: "host", label: "Host" });
    let release: (v: { done: true; historyHead: null }) => void = () => {};
    vi.mocked(api.extractRoomToneBedCommand).mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );
    const first = execute(
      "track.extractRoomTone",
      { trackId: "host" },
      { skipWhen: true },
    );
    expect(
      await execute(
        "track.extractRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "disabled", reason: "Room tone is already changing" });
    release({ done: true, historyHead: null });
    await first;
    expect(api.extractRoomToneBedCommand).toHaveBeenCalledTimes(1);

    vi.mocked(api.clearExtractedRoomToneBedCommand).mockRejectedValue(
      new Error("boom"),
    );
    const failed = await execute(
      "track.clearRoomTone",
      { trackId: "host" },
      { skipWhen: true },
    );
    expect(failed).toMatchObject({ status: "disabled", reason: "boom" });
    expect(toastText()).toContain("Remove room tone failed");
  });

  it("clears on a track with no audio", async () => {
    load({ id: "host", media_path: null });
    vi.mocked(api.clearExtractedRoomToneBedCommand).mockResolvedValue({
      done: true,
      historyHead: HEAD,
    });
    expect(
      await execute(
        "track.clearRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "ok" });
    expect(api.clearExtractedRoomToneBedCommand).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "host",
    );
  });

  it("is refused without audio and on a review link", async () => {
    load({ id: "host", media_path: null });
    expect(
      await execute(
        "track.extractRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "disabled", reason: "Import audio first" });
    load({ id: "host" }, shareProjectKey("tok"));
    expect(
      await execute(
        "track.extractRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({
      status: "disabled",
      reason: "Only the host can change room tone",
    });
    expect(api.extractRoomToneBedCommand).not.toHaveBeenCalled();
  });

  describe("track.replaceRoomTone", () => {
    const bed = { sessionId: "rec-1", participantId: "p_ava" };

    it("sends the chosen session bed for the track and offers Undo", async () => {
      load({ id: "host", label: "Host" });
      vi.mocked(api.replaceRoomToneBedCommand).mockResolvedValue({
        done: true,
        historyHead: HEAD,
      });
      expect(
        await execute(
          "track.replaceRoomTone",
          { trackId: "host", ...bed },
          { skipWhen: true },
        ),
      ).toEqual({ status: "ok" });
      expect(api.replaceRoomToneBedCommand).toHaveBeenCalledWith(
        "/tmp/ep.json",
        { ...bed, trackId: "host" },
      );
      expect(toastText()).toBe("Host now uses that session's room tone");
      expect(useDawStore.getState().feedbackToast?.undo).toBe(HEAD);
    });

    it("is refused until a session's bed is chosen, and sends nothing", async () => {
      load({ id: "host", label: "Host" });
      expect(
        await execute(
          "track.replaceRoomTone",
          { trackId: "host" },
          { skipWhen: true },
        ),
      ).toEqual({ status: "disabled", reason: "Choose a session's room tone" });
      expect(api.replaceRoomToneBedCommand).not.toHaveBeenCalled();
    });

    it("is refused on a review link", async () => {
      load({ id: "host" }, shareProjectKey("tok"));
      expect(
        await execute(
          "track.replaceRoomTone",
          { trackId: "host", ...bed },
          { skipWhen: true },
        ),
      ).toEqual({
        status: "disabled",
        reason: "Only the host can change room tone",
      });
      expect(api.replaceRoomToneBedCommand).not.toHaveBeenCalled();
    });

    it.each([
      ["no_bed", "Host has no recorded room tone from that session to use"],
      [
        "bed_missing",
        "Host cannot use that session's room tone because its file could not be found",
      ],
      [
        "bed_changed",
        "Host cannot use that session's room tone because its file changed on disk",
      ],
      ["already_current", "Host already uses that session's room tone"],
      ["no_track", "Host has no track chosen for that session's room tone"],
      ["missing_track", "Host is no longer in this project"],
      [
        "not_dialogue_track",
        "Host is not a voice track, so it cannot take that session's room tone",
      ],
    ])(
      "says in plain words why a replace did nothing: %s",
      async (reason, text) => {
        load({ id: "host", label: "Host" });
        vi.mocked(api.replaceRoomToneBedCommand).mockResolvedValue({
          done: false,
          reason,
        });
        expect(
          await execute(
            "track.replaceRoomTone",
            { trackId: "host", ...bed },
            { skipWhen: true },
          ),
        ).toEqual({ status: "disabled", reason: text, told: true });
        expect(toastText()).toBe(text);
        expect(useDawStore.getState().feedbackToast?.undo ?? null).toBeNull();
      },
    );

    it("tells a failed send as an error", async () => {
      load({ id: "host", label: "Host" });
      vi.mocked(api.replaceRoomToneBedCommand).mockRejectedValue(
        new Error("boom"),
      );
      expect(
        await execute(
          "track.replaceRoomTone",
          { trackId: "host", ...bed },
          { skipWhen: true },
        ),
      ).toMatchObject({ status: "disabled", reason: "boom" });
      expect(toastText()).toContain("Use room tone from a session failed");
    });
  });

  it("keeps the current room tone without offering Undo", async () => {
    load({ id: "host", label: "Host" });
    vi.mocked(api.keepRoomToneBedCommand).mockResolvedValue({
      done: true,
      historyHead: null,
    });
    expect(
      await execute(
        "track.keepRoomTone",
        { trackId: "host", sessionId: "s2", participantId: "p_a" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "ok" });
    expect(api.keepRoomToneBedCommand).toHaveBeenCalledWith("/tmp/ep.json", {
      sessionId: "s2",
      participantId: "p_a",
    });
    expect(toastText()).toBe("Host keeps its room tone");
    expect(useDawStore.getState().feedbackToast?.undo ?? null).toBeNull();
  });

  it("says why a keep did nothing and asks for a session first", async () => {
    load({ id: "host", label: "Host" });
    vi.mocked(api.keepRoomToneBedCommand).mockResolvedValue({
      done: false,
      reason: "not_waiting",
    });
    await execute(
      "track.keepRoomTone",
      { trackId: "host", sessionId: "s2", participantId: "p_a" },
      { skipWhen: true },
    );
    expect(toastText()).toBe(
      "Host has no new room tone from that session waiting for a choice",
    );
    expect(
      await execute(
        "track.keepRoomTone",
        { trackId: "host" },
        { skipWhen: true },
      ),
    ).toEqual({ status: "disabled", reason: "Choose a session's room tone" });
  });
});
