import { afterEach, describe, expect, it, vi } from "vitest";
import { freshHostRows } from "./recordLinks";
import type { HostRoom } from "./useHostRoom";

const row = { take_index: 0, participant_id: "p_host" };

function room(fields: Partial<HostRoom>): HostRoom {
  return {
    hostSegments: [],
    hostSegmentsSeq: 1,
    refreshHostSegments: () => null,
    ...fields,
  } as unknown as HostRoom;
}

describe("freshHostRows", () => {
  afterEach(() => vi.useRealTimers());

  it("has no rows with no room, or with no poll running (stale cached rows are not fresh)", async () => {
    expect(await freshHostRows(() => null)).toEqual({
      rows: null,
      slow: false,
    });
    const stale = [row] as unknown as HostRoom["hostSegments"];
    expect(await freshHostRows(() => room({ hostSegments: stale }))).toEqual({
      rows: null,
      slow: false,
    });
  });

  it("waits for a poll that began at the click, not the older answer", async () => {
    vi.useFakeTimers();
    const fresh = [row] as unknown as HostRoom["hostSegments"];
    const owner = {};
    let current = room({
      hostSegments: [],
      hostSegmentsSeq: 3,
      hostPollOwner: owner,
      refreshHostSegments: () => 4,
    });
    const pending = freshHostRows(() => current);
    await vi.advanceTimersByTimeAsync(200);
    current = room({
      hostSegments: fresh,
      hostSegmentsSeq: 4,
      hostPollOwner: owner,
    });
    await vi.advanceTimersByTimeAsync(100);
    expect(await pending).toEqual({ rows: fresh, slow: false });
  });

  it("reports unknown rows, not a throw, when the new poll does not answer in time", async () => {
    vi.useFakeTimers();
    const pending = freshHostRows(
      () => room({ hostSegmentsSeq: 3, refreshHostSegments: () => 4 }),
      1000,
    );
    await vi.advanceTimersByTimeAsync(1200);
    expect(await pending).toEqual({ rows: null, slow: true });
  });

  it("gives up at once when the poll goes away or moves to another project", async () => {
    vi.useFakeTimers();
    let current: HostRoom | null = room({
      hostSegmentsSeq: 3,
      hostPollOwner: {},
      refreshHostSegments: () => 4,
    });
    const first = freshHostRows(() => current);
    current = room({ hostSegmentsSeq: 9, hostPollOwner: {} });
    await vi.advanceTimersByTimeAsync(100);
    expect(await first).toEqual({ rows: null, slow: true });
    current = room({
      hostSegmentsSeq: 3,
      hostPollOwner: {},
      refreshHostSegments: () => 4,
    });
    const second = freshHostRows(() => current);
    current = null;
    await vi.advanceTimersByTimeAsync(100);
    expect(await second).toEqual({ rows: null, slow: true });
  });
});
