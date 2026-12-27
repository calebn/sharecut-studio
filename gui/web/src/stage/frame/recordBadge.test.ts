import { describe, expect, it } from "vitest";
import type { HostRoom, RecordSnapshot } from "../../record";
import {
  LIVE_KEYS_TEMPORARY_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
} from "../../system/roomAlertModel";
import { recordBadge } from "./recordBadge";

const guest = (id: string, extra: object = {}) => ({
  participant_id: id,
  role: "guest" as const,
  display_name: id,
  connected: true,
  consented: null,
  muted: false,
  headphones_ack: false,
  ...extra,
});

function roomOf(
  snapshot: Partial<RecordSnapshot> | null,
  overrides: Record<string, unknown> = {},
): HostRoom {
  const full = snapshot && {
    session_id: "s1",
    state: "lobby",
    take_index: -1,
    participants: [],
    caps: { recorded: 0, producers: 0 },
    ...snapshot,
  };
  return {
    snapshot: full,
    state: full?.state,
    capture: {},
    host: undefined,
    sinkError: null,
    upload: { error: null, recoverable: false },
    transportError: null,
    hydrateError: null,
    takeClipping: null,
    hostSegments: [],
    ...overrides,
  } as unknown as HostRoom;
}

const source = {
  captureHealth: null,
  receivedAtMs: 40,
  dropped: false,
  cameraOn: false,
  videoTrouble: false,
  away: true,
  mutedSpeech: false,
} as const;

describe("recordBadge", () => {
  it("says away from Record that the camera is on, beside anything else", () => {
    const camera = { ...source, cameraOn: true };
    expect(recordBadge(roomOf({}), camera)).toEqual({
      kind: "idle",
      camera: true,
    });
    expect(recordBadge(roomOf({}, { micLive: true }), camera)).toEqual({
      kind: "mic",
      camera: true,
    });
    expect(recordBadge(roomOf({ state: "recording" }), camera)).toMatchObject({
      kind: "live",
      camera: true,
    });
    expect(recordBadge(roomOf({}), { ...camera, away: false })).toEqual({
      kind: "idle",
    });
  });

  it("adds the dot away from Record when the take has lost the host's video", () => {
    const trouble = { ...source, videoTrouble: true };
    expect(recordBadge(roomOf({ state: "recording" }), trouble)).toMatchObject({
      kind: "live",
      alert: true,
    });
    expect(recordBadge(roomOf({ state: "paused" }), trouble)).toEqual({
      kind: "paused",
      alert: true,
    });
    expect(
      recordBadge(roomOf({ state: "paused" }), { ...trouble, away: false }),
    ).toEqual({ kind: "paused", alert: false });
  });

  it("is idle with no room or nobody waiting", () => {
    expect(recordBadge(roomOf(null), source)).toEqual({ kind: "idle" });
    expect(recordBadge(roomOf({}), source)).toEqual({ kind: "idle" });
  });

  it("counts the guests connected and not turned away in the lobby", () => {
    const room = roomOf({
      participants: [
        guest("a"),
        guest("b", { consented: true }),
        guest("gone", { connected: false }),
        guest("no", { consented: false }),
        guest("out", { removed: true }),
        guest("p_host", { role: "host" }),
        guest("p_prod", { role: "producer" }),
      ],
    });
    expect(recordBadge(room, source)).toEqual({ kind: "waiting", count: 2 });
  });

  it("carries the snapshot's clock and arrival time while recording", () => {
    const room = roomOf({ state: "recording", recording_ms: 724000 });
    expect(recordBadge(room, source)).toEqual({
      kind: "live",
      clockMs: 724000,
      receivedAtMs: 40,
      alert: false,
    });
  });

  it("is paused while paused", () => {
    expect(recordBadge(roomOf({ state: "paused" }), source)).toEqual({
      kind: "paused",
      alert: false,
    });
  });

  it("fills the saving ring by the people saved", () => {
    const room = roomOf(
      {
        state: "stopped",
        take_index: 0,
        takes: [
          {
            take_index: 0,
            consented_participant_ids: ["p_host", "a"],
          },
        ],
      } as Partial<RecordSnapshot>,
      {
        hostSegments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_host",
            file_ack: true,
          },
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "a",
            file_ack: false,
          },
        ],
      },
    );
    expect(recordBadge(room, source)).toEqual({
      kind: "saving",
      progress: 0.5,
      alert: false,
    });
  });

  it("asks for attention once saving settled with a person who recorded nothing", () => {
    const room = roomOf(
      {
        state: "stopped",
        take_index: 0,
        takes: [
          {
            take_index: 0,
            session_start_wall_ms: 0,
            session_start_iso: "t",
            stopped_wall_ms: 60_000,
            pauses: [],
            consented_participant_ids: ["p_host", "a"],
            segment_reports: { a: 0 },
          },
        ],
      },
      {
        hostSegments: [
          {
            take_index: 0,
            segment_index: 0,
            participant_id: "p_host",
            file_ack: true,
          },
        ],
      },
    );
    expect(recordBadge(room, source)).toEqual({ kind: "alert" });
  });

  it("keeps the stopped badge saving until the reported rolling tail is acknowledged", () => {
    const snapshot: Partial<RecordSnapshot> = {
      state: "stopped",
      take_index: 0,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "t",
          stopped_wall_ms: 1_216_000,
          pauses: [],
          consented_participant_ids: ["p_host"],
          segment_reports: { p_host: 2 },
        },
      ],
    };
    const prefix = {
      take_index: 0,
      segment_index: 0,
      participant_id: "p_host",
      acked_parts: [0],
      file_ack: true,
    };
    const tail = { ...prefix, segment_index: 1 };
    expect(
      recordBadge(roomOf(snapshot, { hostSegments: [prefix] }), source),
    ).toEqual({ kind: "saving", progress: 0, alert: false });
    expect(
      recordBadge(roomOf(snapshot, { hostSegments: [prefix, tail] }), source),
    ).toEqual({ kind: "idle" });
  });

  it("leaves the ring unfilled when a stopped take has nobody to save", () => {
    const room = roomOf({
      state: "stopped",
      take_index: 0,
      takes: [{ take_index: 0, consented_participant_ids: [] }],
    } as unknown as Partial<RecordSnapshot>);
    expect(recordBadge(room, source)).toEqual({
      kind: "saving",
      progress: 0,
      alert: false,
    });
  });

  it("dots a take that can be recovered once it has stopped", () => {
    const room = roomOf(
      {
        state: "stopped",
        take_index: 0,
        takes: [{ take_index: 0, consented_participant_ids: [] }],
      } as unknown as Partial<RecordSnapshot>,
      { upload: { error: null, recoverable: true } },
    );
    expect(recordBadge(room, source)).toMatchObject({
      kind: "saving",
      alert: true,
    });
    expect(recordBadge(room, { ...source, away: false })).toMatchObject({
      alert: false,
    });
  });

  it("does not present a local clock while the socket is down", () => {
    const dropped = { ...source, dropped: true };
    expect(recordBadge(roomOf({ state: "recording" }), dropped)).toEqual({
      kind: "reconnecting",
      alert: false,
    });
    expect(recordBadge(roomOf({ state: "paused" }), dropped)).toEqual({
      kind: "reconnecting",
      alert: false,
    });
    expect(recordBadge(roomOf({}), dropped)).toEqual({ kind: "idle" });
  });

  it("dots a live take only once the third clip lands within 30 s", () => {
    const region = (startMs: number) => ({
      segmentIndex: 0,
      startMs,
      endMs: startMs + 500,
      segmentStartMs: startMs,
    });
    const clipping = (...starts: number[]) => ({
      takeClipping: {
        takeIndex: 0,
        known: true,
        regions: starts.map(region),
      },
    });
    expect(
      recordBadge(roomOf({ state: "recording" }, clipping(0, 5000)), source),
    ).toMatchObject({ kind: "live", alert: false });
    expect(
      recordBadge(
        roomOf({ state: "recording" }, clipping(0, 20000, 40000)),
        source,
      ),
    ).toMatchObject({ kind: "live", alert: false });
    expect(
      recordBadge(
        roomOf({ state: "recording" }, clipping(0, 5000, 30000)),
        source,
      ),
    ).toMatchObject({ kind: "live", alert: true });
  });

  it("adds the alert dot to a live take and stands alone otherwise", () => {
    const failing = { sinkError: "Storage full" };
    expect(
      recordBadge(roomOf({ state: "recording" }, failing), source),
    ).toMatchObject({ kind: "live", alert: true });
    expect(
      recordBadge(roomOf({ state: "paused" }, failing), source),
    ).toMatchObject({ kind: "paused", alert: true });
    expect(
      recordBadge(roomOf({ participants: [guest("a")] }, failing), source),
    ).toEqual({ kind: "alert" });
  });

  it("puts no dot on a row that only says why the room can't be heard (#6557)", () => {
    const room = roomOf(
      { state: "recording" },
      { capture: { monitorError: LIVE_UNSUPPORTED_HOST_COPY } },
    );
    expect(recordBadge(room, source)).toMatchObject({
      kind: "live",
      alert: false,
    });
    const temporary = roomOf(
      { participants: [guest("a")] },
      { capture: { monitorError: LIVE_KEYS_TEMPORARY_COPY } },
    );
    expect(recordBadge(temporary, source)).toEqual({
      kind: "waiting",
      count: 1,
    });
    const failed = roomOf(
      { state: "recording" },
      { capture: { monitorError: "ICE failed" } },
    );
    expect(recordBadge(failed, source)).toMatchObject({
      kind: "live",
      alert: true,
    });
  });

  it("dots the badge for a guest whose link is out of date (#6557)", () => {
    const room = roomOf({ state: "recording" });
    expect(recordBadge(room, { ...source, staleLinks: [] })).toMatchObject({
      alert: false,
    });
    expect(recordBadge(room, { ...source, staleLinks: ["p_a"] })).toMatchObject(
      { kind: "live", alert: true },
    );
  });

  it("dots the badge away from the stage for someone who can't hear the room (#6557)", () => {
    const room = roomOf({ state: "recording" });
    expect(recordBadge(room, { ...source, cantHear: {} })).toMatchObject({
      alert: false,
    });
    expect(
      recordBadge(room, { ...source, cantHear: { p_a: "unsupported" } }),
    ).toMatchObject({ kind: "live", alert: true });
    expect(
      recordBadge(room, { ...source, cantHear: { p_a: "encrypt-failed" } }),
    ).toMatchObject({ kind: "live", alert: true });
    expect(
      recordBadge(room, {
        ...source,
        away: false,
        cantHear: { p_a: "no-link-keys" },
      }),
    ).toMatchObject({ alert: false });
  });

  it("dots the badge for muted speech, not for a mute alone", () => {
    const room = roomOf(
      { state: "recording" },
      { host: guest("p_host", { role: "host", muted: true }) },
    );
    expect(recordBadge(room, source)).toMatchObject({ alert: false });
    expect(recordBadge(room, { ...source, mutedSpeech: true })).toMatchObject({
      kind: "live",
      alert: true,
    });
  });

  it("leaves alerts to the Record stage while on it", () => {
    const room = roomOf({ state: "recording" }, { sinkError: "Storage full" });
    expect(recordBadge(room, { ...source, away: false })).toMatchObject({
      kind: "live",
      alert: false,
    });
  });

  describe("mic on", () => {
    const micRoom = (
      snapshot: Partial<RecordSnapshot> = {},
      overrides: Record<string, unknown> = {},
    ) => roomOf(snapshot, { micLive: true, ...overrides });

    it("shows off-stage when the room is open and nothing else is going on", () => {
      expect(recordBadge(micRoom(), source)).toEqual({ kind: "mic" });
    });

    it("stays quiet on the Record stage", () => {
      expect(recordBadge(micRoom(), { ...source, away: false })).toEqual({
        kind: "idle",
      });
    });

    it("stays quiet with no open room", () => {
      expect(recordBadge(roomOf(null, { micLive: true }), source)).toEqual({
        kind: "idle",
      });
    });

    it("is outranked by people waiting, a take and saving", () => {
      const waiting = micRoom({ participants: [guest("a")] });
      expect(recordBadge(waiting, source)).toEqual({
        kind: "waiting",
        count: 1,
      });
      expect(recordBadge(micRoom({ state: "recording" }), source).kind).toBe(
        "live",
      );
      expect(recordBadge(micRoom({ state: "paused" }), source).kind).toBe(
        "paused",
      );
    });

    it("is outranked by an alert", () => {
      const room = micRoom({}, { sinkError: "disk full" });
      expect(recordBadge(room, source)).toEqual({ kind: "alert" });
    });

    it("is outranked by reconnecting", () => {
      const room = micRoom({ state: "recording" });
      expect(recordBadge(room, { ...source, dropped: true }).kind).toBe(
        "reconnecting",
      );
    });
  });
});
