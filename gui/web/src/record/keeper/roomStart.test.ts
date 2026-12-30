import { describe, expect, it } from "vitest";
import { roomWord } from "../../test/roomWord";
import { RoomStart, type RoomWord } from "./roomStart";

/** Said `saidMs` into the take and heard `lateMs` later, on a clock that starts with it. */
function word(
  saidMs: number,
  lateMs = 0,
  pauses?: [number, number | null][],
): RoomWord {
  const { takes, server_time_ns } = roomWord("room", saidMs, { pauses });
  if (!takes?.[0] || !server_time_ns) throw new Error("no take");
  const roomMs = server_time_ns / 1e6;
  return { take: takes[0], roomMs, heardAt: saidMs + lateMs };
}

describe("RoomStart", () => {
  it("moves to a later start that two words agree on, though it was sure of one", () => {
    // Both of the first words were held up for 4 s.
    const start = new RoomStart(20_000, word(10_000, 4_000), true);
    start.hear(word(20_000, 4_000), 4_000);
    expect(start.joinOffsetMs).toBe(16_000);
    start.hear(word(30_000), 10_000);
    expect(start.joinOffsetMs).toBe(16_000);
    start.hear(word(35_000), 15_000);
    expect(start.joinOffsetMs).toBe(20_000);
  });

  it("keeps the start that the last word before the sound gives when later ones are late", () => {
    const start = new RoomStart(10_000, word(9_960, 40), false);
    start.hear(word(12_000, 1_700), 3_700);
    start.hear(word(16_000, 1_600), 7_600);
    expect(start.joinOffsetMs).toBe(9_960);
    start.hear(word(21_000, 1_500), 12_500);
    expect(start.joinOffsetMs).toBe(9_960);
  });

  it("keeps the end of a take whose sound card ran a little fast", () => {
    const hour = 3_600_000;
    const start = new RoomStart(1_000, word(1_000), false);
    start.hear(word(6_000), 5_000);
    const stopped = word(hour);
    stopped.take = { ...stopped.take, stopped_wall_ms: stopped.roomMs };
    start.hear(stopped, hour - 1_000 + 350);
    expect(start.onRecordMs(hour - 1_000 + 350)).toBe(hour - 1_000 + 350);
    expect(start.onRecordMs(hour + 4_000)).toBe(hour - 1_000);
  });

  it("cuts nothing while it is unsure, nor when the sound may end after Resume", () => {
    const start = new RoomStart(10_000, word(9_000), true);
    start.hear(word(11_000, 0, [[10_500, null]]), 1_000);
    expect(start.settled(1_000)).toBe(false);
    expect(start.onRecordMs(1_000)).toBe(1_000);
    start.hear(word(15_000, 0, [[10_500, 11_500]]), 1_000);
    expect(start.settled(1_000)).toBe(true);
    expect(start.onRecordMs(1_000)).toBe(1_000);
    start.hear(word(16_000, 0, [[10_500, 12_000]]), 1_000);
    expect(start.onRecordMs(1_000)).toBe(500);
  });
});
