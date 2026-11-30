import { afterEach, describe, expect, it, vi } from "vitest";
import { CREATE_HELD_SLOW } from "./hostControls";
import { CreateHeld, freshHostRows } from "./recordLinks";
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

  it("is null with no room, and with no poll that ever answered", async () => {
    expect(await freshHostRows(() => null)).toBeNull();
    expect(await freshHostRows(() => room({ hostSegmentsSeq: 0 }))).toBeNull();
  });

  it("uses the last answer when no poll can run here", async () => {
    const rows = [row] as unknown as HostRoom["hostSegments"];
    expect(await freshHostRows(() => room({ hostSegments: rows }))).toBe(rows);
  });

  it("waits for a poll that began at the click, not the older answer", async () => {
    vi.useFakeTimers();
    const fresh = [row] as unknown as HostRoom["hostSegments"];
    let current = room({
      hostSegments: [],
      hostSegmentsSeq: 3,
      refreshHostSegments: () => 4,
    });
    const pending = freshHostRows(() => current);
    await vi.advanceTimersByTimeAsync(200);
    current = room({ hostSegments: fresh, hostSegmentsSeq: 4 });
    await vi.advanceTimersByTimeAsync(100);
    expect(await pending).toBe(fresh);
  });

  it("holds when the new poll does not answer in time", async () => {
    vi.useFakeTimers();
    const pending = freshHostRows(
      () => room({ hostSegmentsSeq: 3, refreshHostSegments: () => 4 }),
      1000,
    );
    const caught = pending.catch((err: unknown) => err);
    await vi.advanceTimersByTimeAsync(1200);
    const err = await caught;
    expect(err).toBeInstanceOf(CreateHeld);
    expect((err as Error).message).toBe(CREATE_HELD_SLOW);
  });
});
