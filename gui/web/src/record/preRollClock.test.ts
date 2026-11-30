import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { roomPillRendering } from "../system/roomPhase";
import { hostRoomPhase } from "./hostRoomPhase";
import {
  PRE_ROLL_HOLD_MS,
  preRollLeftMs,
  preRollNumeral,
  preRollOpen,
} from "./preRollClock";
import { PRE_ROLL_MS, type RecordSnapshot } from "./types";

function lobby(overrides: Partial<RecordSnapshot> = {}): RecordSnapshot {
  return {
    session_id: "room1",
    state: "lobby",
    take_index: -1,
    participants: [],
    caps: { recorded: 4, producers: 2 },
    ...overrides,
  };
}

const counting = (left: number, extra: Partial<RecordSnapshot> = {}) =>
  lobby({
    pre_roll: { round: 1, requested_wall_ms: 1000, duration_ms: 3000 },
    pre_roll_left_ms: left,
    ...extra,
  });

describe("the Quiet please phase", () => {
  it("reads 3, 2, 1 as the countdown runs", () => {
    const snap = counting(3000);
    const read = (elapsed: number) =>
      hostRoomPhase(snap, { elapsedSinceSnapshotMs: elapsed });
    expect(read(0)).toEqual({ kind: "preroll", secondsLeft: 3 });
    expect(read(500)).toEqual({ kind: "preroll", secondsLeft: 3 });
    expect(read(1000)).toEqual({ kind: "preroll", secondsLeft: 2 });
    expect(read(2100)).toEqual({ kind: "preroll", secondsLeft: 1 });
    expect(read(2999)).toEqual({ kind: "preroll", secondsLeft: 1 });
  });

  it("holds with no numeral after 1, then falls back to waiting; the room never reads 0", () => {
    const snap = counting(3000);
    expect(hostRoomPhase(snap, { elapsedSinceSnapshotMs: 3000 })).toEqual({
      kind: "preroll",
      secondsLeft: null,
    });
    expect(
      hostRoomPhase(snap, {
        elapsedSinceSnapshotMs: 3000 + PRE_ROLL_HOLD_MS - 1,
      }),
    ).toEqual({ kind: "preroll", secondsLeft: null });
    expect(
      hostRoomPhase(snap, { elapsedSinceSnapshotMs: 3000 + PRE_ROLL_HOLD_MS }),
    ).toEqual({ kind: "waiting" });
  });

  it("wins over a room-tone round", () => {
    const snap = counting(2000, {
      room_tone: {
        round: 1,
        requested_wall_ms: 0,
        duration_ms: 60000,
        participant_ids: [],
      },
      countdown_left_ms: 30000,
    });
    expect(hostRoomPhase(snap).kind).toBe("preroll");
  });

  it("is the live take as soon as the snapshot says recording", () => {
    const snap = counting(1000, { state: "recording", take_index: 0 });
    expect(hostRoomPhase(snap).kind).toBe("live");
  });

  it("measures on the server clock, so a re-sent snapshot never reopens an ended round", () => {
    const stale = counting(3000, { server_time_ns: 20_000 * 1e6 });
    expect(preRollLeftMs(stale)).toBe(1000 + 3000 - 20_000);
    expect(hostRoomPhase(stale)).toEqual({ kind: "waiting" });
    const fresh = counting(3000, { server_time_ns: 1000 * 1e6 });
    expect(preRollLeftMs(fresh)).toBe(3000);
    expect(preRollLeftMs(fresh, 1200)).toBe(1800);
  });

  it("is null with no round and open only in the lobby", () => {
    expect(preRollLeftMs(lobby())).toBeNull();
    expect(preRollOpen(lobby())).toBe(false);
    expect(preRollOpen(counting(500))).toBe(true);
    expect(preRollOpen(counting(500, { state: "recording" }))).toBe(false);
    expect(preRollOpen(counting(0))).toBe(false);
  });

  it("clamps the numeral to 1..3", () => {
    expect([3000, 2001, 2000, 1001, 1, 5000].map(preRollNumeral)).toEqual([
      3, 3, 2, 2, 1, 3,
    ]);
  });
});

describe("the Quiet please pill", () => {
  it("reads the numeral, then the bare words in the hold", () => {
    expect(roomPillRendering({ kind: "preroll", secondsLeft: 3 })).toEqual({
      state: "running",
      text: "Quiet please · 3",
    });
    expect(
      roomPillRendering({ kind: "preroll", secondsLeft: 1 }, true).text,
    ).toBe("Quiet please · 1");
    expect(roomPillRendering({ kind: "preroll", secondsLeft: null }).text).toBe(
      "Quiet please",
    );
  });
});

it("keeps the button ring token as long as the server's countdown", () => {
  const tokens = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "../styles/theme/tokens.css"),
    "utf8",
  );
  expect(tokens).toContain(`--motion-pre-roll: ${PRE_ROLL_MS / 1000}s;`);
});
