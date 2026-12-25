import { describe, expect, it } from "vitest";
import type { MonitorVideoSurface } from "./monitorSlotMedia";
import {
  emptySlotBuffers,
  markSlotBufferArrived,
  markSlotBufferFailed,
  markSlotBufferReady,
  planSlotBuffers,
  type SlotBuffers,
  shownSlotBuffer,
} from "./slotBuffers";

const piece = (url: string, quickFp = "fp"): MonitorVideoSurface => ({
  kind: "video",
  url,
  assetKey: url,
  segmentStartSec: 0,
  segmentEndSec: 10,
  tier: "proxy_540p",
  quickFp,
});
const plan = (
  last: SlotBuffers,
  video: MonitorVideoSurface | null,
  upcoming: MonitorVideoSurface | null = null,
  { epoch = 0 } = {},
) => planSlotBuffers(last, { epoch, video, upcoming });
const urls = ({ items }: SlotBuffers) =>
  items.map((item) => item?.surface.url ?? null);
const shown = (buffers: SlotBuffers) =>
  buffers.items[shownSlotBuffer(buffers)]?.surface.url;
const [A, B, C, D] = ["a", "b", "c", "d"].map((url) => piece(url)) as [
  MonitorVideoSurface,
  MonitorVideoSurface,
  MonitorVideoSurface,
  MonitorVideoSurface,
];
const EMPTY = emptySlotBuffers(0);
const loadedA = markSlotBufferArrived(plan(EMPTY, A), "a");

describe("the two videos of a slot", () => {
  it("changes nothing while the same piece plays", () => {
    expect(plan(EMPTY, null)).toBe(EMPTY);
    expect(plan(loadedA, A)).toBe(loadedA);
    expect(plan(loadedA, A, A)).toBe(loadedA);
    const both = plan(loadedA, A, B);
    expect(plan(both, A, B)).toBe(both);
    expect(plan(both, A)).toBe(both);
  });

  it("loads the next piece only once the one that plays has a frame", () => {
    expect(urls(plan(EMPTY, A, B))).toEqual(["a", null]);
    expect(urls(plan(loadedA, A, B))).toEqual(["a", "b"]);
  });

  it("plays the piece that waits in its place, once it has the right frame", () => {
    const both = plan(loadedA, A, B);
    const moved = plan(both, B);
    expect([urls(moved), shown(moved)]).toEqual([["a", "b"], "a"]);
    const there = markSlotBufferArrived(moved, "b");
    expect(shown(there)).toBe("b");
    // Back again: the first one may stand at another moment by now.
    expect(shown(plan(there, A))).toBe("b");
  });

  it("keeps the last frame through several jumps until one has loaded", () => {
    const jumped = plan(loadedA, B);
    expect([urls(jumped), shown(jumped)]).toEqual([["a", "b"], "a"]);
    const again = plan(jumped, C, D);
    expect([urls(again), shown(again)]).toEqual([["a", "c"], "a"]);
    expect(shown(markSlotBufferArrived(again, "c"))).toBe("c");
  });

  it("never shows a piece that was only loading ahead", () => {
    const ahead = plan(EMPTY, null, B);
    expect(shown(plan(ahead, A))).toBe("a");
  });

  it("does not hold a frame of another file or of before a reload", () => {
    expect(shown(plan(loadedA, piece("other", "fp-2")))).toBe("other");
    expect(urls(plan(loadedA, B, null, { epoch: 1 }))).toEqual(["b", null]);
  });

  it("does not hold the frame of a camera that is no longer shown", () => {
    const jumped = plan(loadedA, B);
    expect(shown(plan(jumped, piece("other", "fp-2")))).toBe("other");
  });

  it("keeps a frame on screen while going to and fro before any has loaded", () => {
    let buffers = plan(loadedA, B);
    for (const video of [A, B, A, B]) {
      buffers = plan(buffers, video);
      expect(shown(buffers)).toBe("a");
    }
  });

  it("gives a file that failed an element of its own when it is tried again", () => {
    const smaller = plan(markSlotBufferFailed(loadedA, 0, "a"), B);
    expect([urls(smaller), shown(smaller)]).toEqual([["a", "b"], "a"]);
    // The same update can clear the failure and say that the smaller file is there.
    const again = plan(markSlotBufferArrived(smaller, "b"), A);
    expect(again.items[0]).toMatchObject({ element: 1, hasPicture: false });
    expect(shown(again)).toBe("b");
    expect(again.items[1]?.element).toBe(0);
  });

  it("does so behind a hole in the picture too", () => {
    const failed = markSlotBufferFailed(plan(loadedA, A, B), 1, "b");
    expect(plan(failed, null, B).items[1]).toMatchObject({ element: 1 });
  });

  it("plays a jump in one file from the one that waits there, else seeks", () => {
    const at = (showSec: number, fileSec: number) => ({
      ...A,
      place: { showSec, fileSec, rate: 1 },
    });
    const [before, after] = [at(0, 0), at(5, 8)];
    const playing = markSlotBufferArrived(plan(EMPTY, before), "a");
    const both = plan(playing, before, after);
    expect(urls(both)).toEqual(["a", "a"]);
    expect(plan(both, after).playing).toBe(0);
    const ready = markSlotBufferReady(both, after);
    expect(plan(ready, after).playing).toBe(1);
    // Drift moves the file by a frame or two, and the one that plays evens that out.
    const drifted = plan(playing, before, at(5, 5.06));
    expect(urls(drifted)).toEqual(["a", null]);
    expect(plan(drifted, at(5, 5.06)).playing).toBe(0);
  });

  it("keeps only the next piece where the show has no picture", () => {
    const both = plan(loadedA, A, B);
    const hole = plan(both, null, B);
    expect([urls(hole), shown(hole)]).toEqual([[null, "b"], undefined]);
    expect(plan(hole, null, B)).toBe(hole);
    expect(shown(plan(hole, B))).toBe("b");
    expect(urls(plan(both, null))).toEqual([null, null]);
    expect(urls(plan(loadedA, null, B))).toEqual([null, "b"]);
  });
});
