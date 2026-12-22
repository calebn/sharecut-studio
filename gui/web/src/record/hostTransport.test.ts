import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { ApiError } from "../utils/apiError";
import { useRecordHostStore } from "./hostStore";
import { submitHostRecordTransport } from "./hostTransport";

const postHost = vi.fn();
const loadState = vi.fn();
const publishCloseGuard = vi.hoisted(() => vi.fn());
const prepareStorage = vi.hoisted(() => vi.fn());

vi.mock("../desktop/useDesktopCloseGuard", () => ({
  publishDesktopCloseGuard: publishCloseGuard,
}));
vi.mock("./hostKeeperStorage", () => ({
  prepareHostKeeperStorage: () => prepareStorage(),
}));

vi.mock("../api", () => ({
  postHostRecordCommand: (...args: unknown[]) => postHost(...args),
  loadHostRecordState: (...args: unknown[]) => loadState(...args),
}));

describe("submitHostRecordTransport", () => {
  beforeEach(() => {
    postHost.mockReset();
    loadState.mockReset();
    prepareStorage.mockReset();
    prepareStorage.mockResolvedValue(undefined);
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.setState({
      startPending: false,
    });
    publishCloseGuard.mockClear();
  });

  it("posts RoomToneCountdown without invalidating an in-flight Start", async () => {
    const snap = {
      session_id: "room1",
      state: "lobby",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    };
    let finishStart: (value: unknown) => void = () => undefined;
    postHost.mockImplementationOnce(
      () => new Promise((resolve) => (finishStart = resolve)),
    );
    const start = submitHostRecordTransport("Start");
    await vi.waitFor(() => expect(postHost).toHaveBeenCalledTimes(1));
    postHost.mockResolvedValueOnce({ ...snap, room_tone: { round: 1 } });
    await submitHostRecordTransport("RoomToneCountdown");
    finishStart({ ...snap, state: "recording" });
    await start;
    expect(postHost).toHaveBeenLastCalledWith(
      "/tmp/p.json",
      "RoomToneCountdown",
      {},
    );
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
  });

  it("posts Consent and shows the snapshot it returns", async () => {
    const snap = {
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    };
    postHost.mockResolvedValueOnce(snap);
    await submitHostRecordTransport("Consent", { accepted: false });
    expect(postHost).toHaveBeenCalledWith("/tmp/p.json", "Consent", {
      accepted: false,
    });
    expect(useRecordHostStore.getState().snapshot?.session_id).toBe("room1");
  });

  it("starts without preparing this device's storage when the host mic is off", async () => {
    const host = {
      participant_id: "p_host",
      role: "host",
      display_name: "Host",
      connected: true,
      consented: false,
      muted: false,
      headphones_ack: true,
    };
    const snap = {
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [host],
      caps: { recorded: 4, producers: 2 },
    };
    useRecordHostStore.getState().setSnapshot(snap as never);
    postHost.mockResolvedValueOnce({ ...snap, state: "recording" });
    await submitHostRecordTransport("Start");
    expect(prepareStorage).not.toHaveBeenCalled();
    expect(postHost).toHaveBeenCalledWith("/tmp/p.json", "Start", {});
  });

  it("posts SetTarget without invalidating an in-flight Start", async () => {
    const snap = {
      session_id: "room1",
      state: "lobby",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    };
    let finishStart: (value: unknown) => void = () => undefined;
    postHost.mockImplementationOnce(
      () => new Promise((resolve) => (finishStart = resolve)),
    );
    const start = submitHostRecordTransport("Start");
    await vi.waitFor(() => expect(postHost).toHaveBeenCalledTimes(1));
    postHost.mockResolvedValueOnce({ ...snap, target: { kind: "end" } });
    await submitHostRecordTransport("SetTarget", { target: { kind: "end" } });
    finishStart({ ...snap, state: "recording" });
    await start;
    expect(postHost).toHaveBeenLastCalledWith("/tmp/p.json", "SetTarget", {
      target: { kind: "end" },
    });
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
  });

  it("posts SetGuestsSeeNotes without invalidating an in-flight Start", async () => {
    const snap = {
      session_id: "room1",
      state: "lobby",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    };
    let finishStart: (value: unknown) => void = () => undefined;
    postHost.mockImplementationOnce(
      () => new Promise((resolve) => (finishStart = resolve)),
    );
    const start = submitHostRecordTransport("Start");
    await vi.waitFor(() => expect(postHost).toHaveBeenCalledTimes(1));
    postHost.mockResolvedValueOnce({ ...snap, guests_see_notes: true });
    await submitHostRecordTransport("SetGuestsSeeNotes", { enabled: true });
    expect(useRecordHostStore.getState().snapshot?.guests_see_notes).toBe(true);
    finishStart({ ...snap, state: "recording" });
    await start;
    expect(postHost).toHaveBeenLastCalledWith(
      "/tmp/p.json",
      "SetGuestsSeeNotes",
      { enabled: true },
    );
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
  });

  it("posts Start and stores the returned snapshot", async () => {
    postHost.mockResolvedValue({
      session_id: "room1",
      state: "recording",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    await submitHostRecordTransport("Start");
    expect(postHost).toHaveBeenCalledWith("/tmp/p.json", "Start", {});
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("arms the close guard before Start reaches the server", async () => {
    let finishStart: (value: unknown) => void = () => undefined;
    postHost.mockImplementationOnce(() => {
      expect(publishCloseGuard).toHaveBeenCalledWith(true, "host");
      expect(useRecordHostStore.getState().startPending).toBe(true);
      return new Promise((resolve) => {
        finishStart = resolve;
      });
    });
    const pending = submitHostRecordTransport("Start");
    await vi.waitFor(() => expect(postHost).toHaveBeenCalledTimes(1));
    expect(useRecordHostStore.getState().startPending).toBe(true);
    useRecordHostStore.getState().setSnapshot({
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    expect(useRecordHostStore.getState().startPending).toBe(true);
    finishStart({
      session_id: "room1",
      state: "recording",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    await pending;
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("keeps the guard armed if Start may have succeeded but status is unavailable", async () => {
    useRecordHostStore.getState().setSnapshot({
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
      server_time_ns: 100,
    });
    postHost.mockRejectedValueOnce(new Error("response lost"));
    loadState.mockRejectedValueOnce(new Error("status unavailable"));
    await expect(submitHostRecordTransport("Start")).rejects.toThrow(
      "status unavailable",
    );
    expect(useRecordHostStore.getState().startPending).toBe(true);
    useRecordHostStore.getState().setSnapshot({
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
      server_time_ns: 100,
    });
    expect(useRecordHostStore.getState().startPending).toBe(true);
    useRecordHostStore.getState().setSnapshot({
      session_id: "room1",
      state: "stopped",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
      server_time_ns: 101,
    });
    // A newer read is not proof that a delayed Start has finished.
    expect(useRecordHostStore.getState().startPending).toBe(true);
  });

  it("retains uncertainty when fallback reads lobby before Start commits", async () => {
    postHost.mockRejectedValueOnce(new Error("response lost"));
    loadState.mockResolvedValueOnce({
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    await expect(submitHostRecordTransport("Start")).rejects.toThrow(
      "response lost",
    );
    expect(useRecordHostStore.getState().startPending).toBe(true);
  });

  it("ignores a stale Start after Pause has already stored a snapshot", async () => {
    let resolveStart: (value: unknown) => void = () => undefined;
    postHost.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStart = resolve;
        }),
    );
    postHost.mockResolvedValueOnce({
      session_id: "room1",
      state: "paused",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    const startP = submitHostRecordTransport("Start");
    await vi.waitFor(() => expect(postHost).toHaveBeenCalledTimes(1));
    await submitHostRecordTransport("Pause");
    expect(useRecordHostStore.getState().startPending).toBe(false);
    resolveStart({
      session_id: "room1",
      state: "recording",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    await startP;
    expect(useRecordHostStore.getState().snapshot?.state).toBe("paused");
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("does not post Start when local storage preflight fails", async () => {
    prepareStorage.mockRejectedValueOnce(new Error("quota"));
    await expect(submitHostRecordTransport("Start")).rejects.toThrow("quota");
    expect(postHost).not.toHaveBeenCalled();
    expect(publishCloseGuard).not.toHaveBeenCalled();
    expect(useRecordHostStore.getState().startPending).toBe(false);
  });

  it("waits for local storage before posting Start", async () => {
    let resolveStorage: () => void = () => undefined;
    prepareStorage.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveStorage = resolve;
        }),
    );
    postHost.mockResolvedValue({ state: "recording" });
    const start = submitHostRecordTransport("Start");
    expect(postHost).not.toHaveBeenCalled();
    resolveStorage();
    await start;
    expect(postHost).toHaveBeenCalledOnce();
  });

  it("heals a 400 when the session is already in the expected state", async () => {
    postHost.mockRejectedValueOnce(new Error("cannot start from recording"));
    loadState.mockResolvedValueOnce({
      session_id: "room1",
      state: "recording",
      take_index: 0,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
    });
    await submitHostRecordTransport("Start");
    expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
  });

  describe("a Start the server refused", () => {
    const room = (extra: Record<string, unknown> = {}) => ({
      session_id: "room1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      start_blockers: [],
      participants: [],
      caps: { recorded: 4, producers: 2 },
      ...extra,
    });

    it("stores the reread room and clears the close guard when someone is still waiting", async () => {
      postHost.mockRejectedValueOnce(
        new ApiError(
          "cannot start: Ava has not accepted recording",
          "record_start_waiting",
          400,
        ),
      );
      loadState.mockResolvedValueOnce(
        room({
          start_blockers: [
            {
              code: "consent_pending",
              participant_id: "p_a",
              display_name: "Ava",
            },
          ],
        }),
      );
      await expect(submitHostRecordTransport("Start", {})).rejects.toThrow(
        /Ava/,
      );
      expect(
        useRecordHostStore.getState().snapshot?.start_blockers?.[0],
      ).toMatchObject({ participant_id: "p_a" });
      expect(useRecordHostStore.getState().startPending).toBe(false);
    });

    it("says nothing when another screen already has the take recording", async () => {
      postHost.mockRejectedValueOnce(
        new ApiError("start superseded: the take already changed", null, 400),
      );
      loadState.mockResolvedValueOnce(
        room({ state: "recording", take_index: 0 }),
      );
      await expect(
        submitHostRecordTransport("Start", { expected_take_index: -1 }),
      ).resolves.toBeUndefined();
      expect(useRecordHostStore.getState().snapshot?.state).toBe("recording");
      expect(useRecordHostStore.getState().startPending).toBe(false);
    });

    it("tells the host to press Record again when the take is somewhere else", async () => {
      postHost.mockRejectedValueOnce(
        new ApiError("start superseded: the take already changed", null, 400),
      );
      loadState.mockResolvedValueOnce(
        room({ state: "stopped", take_index: 0 }),
      );
      await expect(
        submitHostRecordTransport("Start", { expected_take_index: -1 }),
      ).rejects.toThrow(
        "The take changed on another screen. Press Record again.",
      );
      expect(useRecordHostStore.getState().startPending).toBe(false);
    });

    it("does not store a reread room that belongs to a project the host has left", async () => {
      postHost.mockRejectedValueOnce(
        new ApiError("cannot start", "record_start_waiting", 400),
      );
      loadState.mockImplementationOnce(async () => {
        useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
        return room({ server_time_ns: 7 });
      });
      await expect(submitHostRecordTransport("PreRoll", {})).rejects.toThrow();
      expect(useRecordHostStore.getState().snapshot).toBeNull();
    });

    it("stores the reread room after a PreRoll refused for a guest who is waiting", async () => {
      postHost.mockRejectedValueOnce(
        new ApiError("cannot start", "record_start_waiting", 400),
      );
      loadState.mockResolvedValueOnce(room({ server_time_ns: 7 }));
      await expect(submitHostRecordTransport("PreRoll", {})).rejects.toThrow();
      expect(useRecordHostStore.getState().snapshot?.server_time_ns).toBe(7);
    });
  });
});
