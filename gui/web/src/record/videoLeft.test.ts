import { describe, expect, it } from "vitest";
import { recordSnapshot } from "../test/fixtures";
import type { SendEntry } from "./keeper/videoSendQueue";
import type { TakeState } from "./types";
import { videoLeftOf, videoReportDue } from "./videoLeft";

type Said = number | null | undefined;

const roomOf = (...takes: (Said | { discarded: Said })[]) =>
  recordSnapshot({
    takes: takes.map((said, take_index): TakeState => {
      const discarded = typeof said === "object" && said !== null;
      const left = discarded ? said.discarded : said;
      return {
        take_index,
        session_start_wall_ms: 0,
        session_start_iso: "",
        pauses: [],
        consented_participant_ids: [],
        discarded,
        video_left: left === undefined ? { other: 9 } : { other: 9, g1: left },
      };
    }),
  });

describe("videoLeftOf", () => {
  it.each<[string, ReturnType<typeof roomOf>, Said]>([
    ["nothing said", roomOf(undefined, undefined), undefined],
    ["an older room without the field", recordSnapshot({}), undefined],
    ["all sent", roomOf(0, undefined, 0), 0],
    ["the sum over takes", roomOf(3, 0, 4), 7],
    ["one take unknown", roomOf(3, null, 4), null],
    ["only discarded takes", roomOf({ discarded: null }), 0],
    ["a discarded take beside a kept one", roomOf({ discarded: 5 }, 3), 3],
  ])("reads %s", (_, room, left) => {
    expect(videoLeftOf(room, "g1")).toBe(left);
  });
});

describe("videoReportDue", () => {
  const facts = { bytes: 5, durationSec: 1, sha256: "a" };
  const at = (take: number, segment = 0) => ({
    key: `${String(take)}:${String(segment)}`,
    take,
    segment,
    durable: true,
  });
  const queued = (take: number, segment = 0): SendEntry => ({
    ...at(take, segment),
    ...facts,
    state: "queued",
    storedBytes: 2,
    reason: null,
  });
  const open = (take: number, segment = 0): SendEntry => ({
    ...at(take, segment),
    state: "open",
  });
  const refused = (take: number): SendEntry => ({
    ...at(take),
    state: "stopped",
    code: "video_quota_exceeded",
  });
  const due = (
    room: ReturnType<typeof roomOf>,
    entries: SendEntry[],
    { checking = false, read = true } = {},
  ) => {
    const report = videoReportDue(room, "g1", {
      entries,
      checking,
      isRead: () => read,
    });
    return report && [report.take, report.leftBytes];
  };

  it.each<[string, ReturnType<typeof due>, [number, number | null] | null]>([
    ["a take without video", due(roomOf(undefined), []), null],
    ["whole segments", due(roomOf(null), [queued(0), queued(0, 1)]), [0, 10]],
    ["what the room has right", due(roomOf(5), [queued(0)]), null],
    [
      "a take being recorded, whatever waits of it",
      due(roomOf(5), [queued(0), open(0, 1), queued(0, 2)]),
      [0, null],
    ],
    ["the first take of two", due(roomOf(5, undefined), [queued(1)]), [0, 0]],
    [
      "video that can't be sent at all",
      due(roomOf(null), [refused(0)]),
      [0, 0],
    ],
    ["a take this page has nothing of", due(roomOf(null), []), [0, 0]],
    ["a take nobody can tell of", due(roomOf(null), [], { read: false }), null],
    [
      "a take of its own without storage",
      due(roomOf(null), [queued(0)], { read: false }),
      [0, 5],
    ],
    ["a discarded take", due(roomOf({ discarded: null }), [queued(0)]), null],
    ["a take the room doesn't list", due(roomOf(undefined), [open(4)]), null],
    [
      "news while the device is read",
      due(roomOf(undefined), [queued(0)], { checking: true }),
      [0, null],
    ],
    [
      "an amount while the device is read",
      due(roomOf(9), [queued(0)], { checking: true }),
      null,
    ],
    [
      "nothing left while the device is read",
      due(roomOf(9), [], { checking: true }),
      null,
    ],
  ])("for %s", (_, report, expected) => {
    expect(report).toEqual(expected);
  });
});
