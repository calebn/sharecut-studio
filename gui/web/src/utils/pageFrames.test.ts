import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubRaf } from "../test/raf";
import { requestPageFrame, shareFramesOf } from "./pageFrames";

function otherWindow() {
  const waiting = new Map<number, FrameRequestCallback>();
  let next = 0;
  const view = {
    requestAnimationFrame: (callback: FrameRequestCallback) => {
      next += 1;
      waiting.set(next, callback);
      return next;
    },
    cancelAnimationFrame: (id: number) => waiting.delete(id),
  } as unknown as Window;
  const fire = () => {
    const now = [...waiting.values()];
    waiting.clear();
    for (const callback of now) callback(0);
  };
  return { view, waiting, fire };
}

describe("requestPageFrame", () => {
  let now = 0;
  beforeEach(() => {
    now += 10_000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("ticks once per refresh while the page is in sight, and on in the window once it is covered", () => {
    const page = stubRaf();
    const other = otherWindow();
    const stop = shareFramesOf(other.view);
    const tick = vi.fn(() => {
      requestPageFrame(tick);
    });
    requestPageFrame(tick);
    for (let i = 0; i < 60; i += 1) {
      now += 16;
      page.fire(now);
      other.fire();
    }
    expect(tick).toHaveBeenCalledTimes(60);
    for (let i = 0; i < 60; i += 1) {
      now += 16;
      other.fire();
    }
    // It waits a moment before it takes the page for covered.
    expect(tick.mock.calls.length).toBeGreaterThan(110);
    page.fire(now);
    other.fire();
    expect(page.pendingCount()).toBe(1);
    expect(other.waiting.size).toBe(1);
    stop();
  });

  it("cancels in both, and leaves a window that is gone alone", () => {
    const page = stubRaf();
    const other = otherWindow();
    const stop = shareFramesOf(other.view);
    const callback = vi.fn();
    requestPageFrame(callback).cancel();
    other.fire();
    page.fire(16);
    expect(callback).not.toHaveBeenCalled();
    stop();
    requestPageFrame(callback);
    expect(other.waiting.size).toBe(0);
  });
});
