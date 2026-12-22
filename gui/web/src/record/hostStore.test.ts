import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import { recordSnapshot } from "../test/fixtures";
import { recordRoomStatus, useRecordHostStore } from "./hostStore";
import type { RecordSnapshot } from "./types";

const scope = {
  projectPath: "/tmp/preview.json",
  playheadSec: 20,
  seekRevision: 1,
  zoomPxPerSec: 10,
};
const pan = {
  ...scope,
  geometry: { scrollLeft: 1200, lineOffsetPx: 100, zoomPxPerSec: 10 },
  scrollLeft: 1200,
};
const projection = { ...scope, requestedLeft: 1200, appliedLeft: 573 };

describe("record host preview lifetime", () => {
  beforeEach(() => {
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore
      .getState()
      .setSnapshot(recordSnapshot({ state: "paused", server_time_ns: 10 }));
    timelineViewportRegistry.setVisualPan(pan);
    timelineViewportRegistry.setLayoutProjection(projection);
  });

  afterEach(() => {
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.getState().resetConnection();
    timelineViewportRegistry.clear();
  });

  it.each<Partial<RecordSnapshot> | null>([
    { state: "stopped", server_time_ns: 11 },
    { state: "lobby", server_time_ns: 11 },
    { state: "paused", take_index: 1, server_time_ns: 11 },
    { state: "paused", session_id: "replacement", server_time_ns: 1 },
    null,
  ])(
    "expires retained preview navigation on accepted replacement %j",
    (change) => {
      const snapshot = change === null ? null : recordSnapshot(change);
      useRecordHostStore.getState().setSnapshot(snapshot);
      expect(useRecordHostStore.getState().snapshot).toBe(snapshot);
      expect(timelineViewportRegistry.getVisualPan()).toBeNull();
      expect(timelineViewportRegistry.getLayoutProjection()).toBeNull();
      if (snapshot === null)
        expect(useRecordHostStore.getState().receivedAtMs).toBeNull();
    },
  );

  it("applies a newer snapshot that differs only in watchers", () => {
    useRecordHostStore
      .getState()
      .setSnapshot(
        recordSnapshot({ state: "paused", server_time_ns: 11, watchers: 0 }),
      );
    useRecordHostStore
      .getState()
      .setSnapshot(
        recordSnapshot({ state: "paused", server_time_ns: 12, watchers: 2 }),
      );
    expect(useRecordHostStore.getState().snapshot?.watchers).toBe(2);
  });

  it.each<Partial<RecordSnapshot>>([
    { state: "stopped", server_time_ns: 9 },
    { state: "stopped", server_time_ns: 10 },
    { state: "stopped" },
    { state: "paused", take_index: 1, server_time_ns: 9 },
  ])(
    "preserves valid preview navigation when rejecting snapshot %j",
    (change) => {
      const before = useRecordHostStore.getState();
      useRecordHostStore.getState().setSnapshot(recordSnapshot(change));
      expect(useRecordHostStore.getState()).toBe(before);
      expect(timelineViewportRegistry.getVisualPan()).toBe(pan);
      expect(timelineViewportRegistry.getLayoutProjection()).toBe(projection);
    },
  );

  it.each([null, "stopped", "lobby"] as const)(
    "preserves ordinary layout projection with no live preview in %s",
    (state) => {
      useRecordHostStore
        .getState()
        .setSnapshot(
          state === null ? null : recordSnapshot({ state, server_time_ns: 11 }),
        );
      timelineViewportRegistry.setVisualPan(null);
      timelineViewportRegistry.setLayoutProjection(projection);
      useRecordHostStore
        .getState()
        .setSnapshot(
          state === null ? null : recordSnapshot({ state, server_time_ns: 12 }),
        );
      expect(timelineViewportRegistry.getLayoutProjection()).toBe(projection);
    },
  );

  it("preserves a live take through resume, pause and socket disconnect", () => {
    for (const state of ["recording", "paused"] as const) {
      useRecordHostStore.getState().setSnapshot(
        recordSnapshot({
          state,
          server_time_ns: state === "recording" ? 11 : 12,
        }),
      );
      expect(useRecordHostStore.getState().snapshot?.state).toBe(state);
      expect(timelineViewportRegistry.getVisualPan()).toBe(pan);
      expect(timelineViewportRegistry.getLayoutProjection()).toBe(projection);
    }
    useRecordHostStore.getState().setConnected(true);
    useRecordHostStore.getState().setConnected(false);
    expect(useRecordHostStore.getState().dropped).toBe(true);
    expect(timelineViewportRegistry.getVisualPan()).toBe(pan);
    expect(timelineViewportRegistry.getLayoutProjection()).toBe(projection);
  });
});

describe("ended room tombstone", () => {
  const store = () => useRecordHostStore.getState();

  beforeEach(() => {
    useRecordHostStore.setState({ endedSessionId: null, snapshot: null });
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
  });

  afterEach(() => {
    useRecordHostStore.setState({ endedSessionId: null, snapshot: null });
  });

  it("clears the room and ignores a late snapshot for it", () => {
    store().markEnded("s1");
    expect(store().snapshot).toBeNull();
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(store().snapshot).toBeNull();
  });

  it("applies snapshots again once Undo lifts it", () => {
    store().markEnded("s1");
    store().liftEnded("s1");
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(store().snapshot?.session_id).toBe("s1");
  });

  it("does not let Undo of another room lift it", () => {
    store().markEnded("s1");
    store().liftEnded("s2");
    expect(store().endedSessionId).toBe("s1");
  });

  it("clears when a different session arrives", () => {
    store().markEnded("s1");
    store().setSnapshot(recordSnapshot({ session_id: "s2", state: "lobby" }));
    expect(store().snapshot?.session_id).toBe("s2");
    expect(store().endedSessionId).toBeNull();
  });

  it("marks a room that is not on stage without touching the stage's", () => {
    store().markEnded("s9");
    expect(store().snapshot?.session_id).toBe("s1");
    expect(store().endedSessionId).toBe("s9");
  });
});

describe("the held Quiet please countdown", () => {
  const lobby = (sessionId = "room1", state = "lobby" as const) => ({
    session_id: sessionId,
    state,
    take_index: -1,
    participants: [],
    caps: { recorded: 4, producers: 2 },
  });
  const held = { round: 1, sessionId: "room1", dueAtMs: 10, armedAtMs: 0 };

  it("survives a snapshot of the same lobby and clears when the room changes, starts or ends", () => {
    const store = useRecordHostStore;
    store.getState().setSnapshot(null);
    store.getState().setSnapshot({ ...lobby(), server_time_ns: 1 });
    store.getState().setPreRoll(held);
    store.getState().setSnapshot({ ...lobby(), server_time_ns: 2 });
    expect(store.getState().preRoll).toEqual(held);
    store.getState().setSnapshot({ ...lobby("room2"), server_time_ns: 3 });
    expect(store.getState().preRoll).toBeNull();

    store.getState().setPreRoll({ ...held, sessionId: "room2" });
    store.getState().setSnapshot({
      ...lobby("room2", "recording" as never),
      server_time_ns: 4,
    });
    expect(store.getState().preRoll).toBeNull();

    store.getState().setPreRoll({ ...held, sessionId: "room2" });
    store.getState().markEnded("room2");
    expect(store.getState().preRoll).toBeNull();
  });

  it("bumps recoveryRefreshTick on markEnded and liftEnded", () => {
    const store = useRecordHostStore;
    const before = store.getState().recoveryRefreshTick;
    store.getState().markEnded("room-undo");
    expect(store.getState().recoveryRefreshTick).toBe(before + 1);
    store.getState().liftEnded("room-undo");
    expect(store.getState().recoveryRefreshTick).toBe(before + 2);
    expect(store.getState().endedSessionId).toBeNull();
  });
});

describe("the host's transport alert", () => {
  const room = (extra: Partial<RecordSnapshot>): RecordSnapshot => ({
    session_id: "room1",
    state: "lobby",
    take_index: -1,
    participants: [],
    caps: { recorded: 4, producers: 2 },
    ...extra,
  });

  it("clears when a new take begins and stays through later snapshots of the same take", () => {
    const store = useRecordHostStore;
    store.getState().setSnapshot(null);
    store.getState().setSnapshot(room({ server_time_ns: 1 }));
    store.getState().setTransportError("Ava needs to join again.");
    store.getState().setSnapshot(room({ server_time_ns: 2 }));
    expect(store.getState().transportError).not.toBeNull();
    store
      .getState()
      .setSnapshot(
        room({ state: "recording", take_index: 0, server_time_ns: 3 }),
      );
    expect(store.getState().transportError).toBeNull();
    store.getState().setTransportError("Later alert.");
    store
      .getState()
      .setSnapshot(
        room({ state: "recording", take_index: 0, server_time_ns: 4 }),
      );
    expect(store.getState().transportError).toBe("Later alert.");
  });
});

describe("record room status", () => {
  const store = () => useRecordHostStore.getState();
  const reset = () =>
    useRecordHostStore.setState({
      endedSessionId: null,
      snapshot: null,
      connected: false,
      recordAttachFailed: false,
      recordSettled: false,
    });

  beforeEach(reset);
  afterEach(reset);

  it("is open with a snapshot, none when attached without one, unknown otherwise", () => {
    const status = () => recordRoomStatus(store());
    expect(status()).toBe("unknown");
    store().setConnected(true);
    expect(status()).toBe("unknown");
    store().settleRecord();
    expect(status()).toBe("none");
    store().setRecordAttachFailed(true);
    expect(status()).toBe("unknown");
    store().setConnected(false);
    store().setRecordAttachFailed(false);
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(status()).toBe("open");
  });

  it("is unknown between a socket open and the first record frame, and again after a reopen or a reset", () => {
    store().setConnected(true);
    store().settleRecord();
    store().setConnected(false);
    store().setConnected(true);
    expect(recordRoomStatus(store())).toBe("unknown");
    store().settleRecord();
    store().resetConnection();
    store().setConnected(true);
    expect(recordRoomStatus(store())).toBe("unknown");
  });

  it("settles on an applied snapshot but not on one an ended room drops", () => {
    store().setConnected(true);
    store().markEnded("s1");
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(store().recordSettled).toBe(false);
    store().setSnapshot(recordSnapshot({ session_id: "s2", state: "lobby" }));
    expect(store().recordSettled).toBe(true);
  });

  it("is unknown again after End room then Undo until a record frame confirms", () => {
    store().setConnected(true);
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    store().markEnded("s1");
    expect(recordRoomStatus(store())).toBe("none");
    store().liftEnded("s1");
    expect(recordRoomStatus(store())).toBe("unknown");
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(recordRoomStatus(store())).toBe("open");
  });

  it("clears an attach failure on an applied snapshot, a fresh socket and a reset", () => {
    store().setRecordAttachFailed(true);
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    expect(store().recordAttachFailed).toBe(false);
    store().setRecordAttachFailed(true);
    store().setConnected(true);
    expect(store().recordAttachFailed).toBe(false);
    store().setRecordAttachFailed(true);
    store().resetConnection();
    expect(store().recordAttachFailed).toBe(false);
  });

  it("keeps an attach failure through a null snapshot and an ended room, which then reads none", () => {
    store().setConnected(true);
    store().settleRecord();
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    store().setRecordAttachFailed(true);
    store().setSnapshot(null);
    expect(store().recordAttachFailed).toBe(true);
    store().setRecordAttachFailed(false);
    store().setSnapshot(recordSnapshot({ session_id: "s1", state: "lobby" }));
    store().markEnded("s1");
    expect(recordRoomStatus(store())).toBe("none");
  });
});

describe("the start prompt", () => {
  const pending = {
    code: "consent_pending" as const,
    participant_id: "p_ben",
    display_name: "Ben",
  };
  const lobby = (extra: Partial<RecordSnapshot> = {}) =>
    recordSnapshot({
      state: "lobby",
      take_index: -1,
      start_blockers: [pending],
      server_time_ns: 1,
      ...extra,
    });

  beforeEach(() => {
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.getState().setSnapshot(lobby());
    useRecordHostStore.getState().setStartPromptOpen(true);
  });

  afterEach(() => {
    useRecordHostStore.getState().setSnapshot(null);
    useRecordHostStore.getState().setStartPromptOpen(false);
  });

  it("stays open while the same room still has someone pending", () => {
    useRecordHostStore.getState().setSnapshot(lobby({ server_time_ns: 2 }));
    expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
    useRecordHostStore.getState().setSnapshot(
      lobby({
        state: "stopped",
        take_index: 0,
        server_time_ns: 3,
      }),
    );
    expect(useRecordHostStore.getState().startPromptOpen).toBe(true);
  });

  it.each<[string, Partial<RecordSnapshot>]>([
    ["everyone has joined", { start_blockers: [], server_time_ns: 2 }],
    ["the room is replaced", { session_id: "other", server_time_ns: 2 }],
    ["a take opens", { state: "recording", take_index: 0, server_time_ns: 2 }],
    [
      "nobody is in the room",
      { start_blockers: [{ code: "no_recorder" }], server_time_ns: 2 },
    ],
  ])("closes when %s", (_name, change) => {
    useRecordHostStore.getState().setSnapshot(lobby(change));
    expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
  });

  it("closes when the room ends", () => {
    useRecordHostStore.getState().markEnded("sess-1");
    expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
  });
});
