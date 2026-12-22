import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { afterPaint } from "./afterPaint";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("runs once, in a task after the frame", () => {
  const run = vi.fn();
  afterPaint(run);
  vi.advanceTimersToNextFrame();
  expect(run).not.toHaveBeenCalled();
  vi.advanceTimersByTime(500);
  expect(run).toHaveBeenCalledTimes(1);
});

it("waits 1000 ms when no frame is drawn", () => {
  vi.spyOn(window, "requestAnimationFrame").mockReturnValue(0);
  const run = vi.fn();
  afterPaint(run);
  vi.advanceTimersByTime(999);
  expect(run).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(run).toHaveBeenCalledTimes(1);
});

it.each(["pointerdown", "keydown", "click"])(
  "runs once, before the page sees a %s that comes first",
  (type) => {
    const seen: string[] = [];
    const page = () => seen.push("page");
    document.body.addEventListener(type, page);
    afterPaint(() => seen.push("run"));
    document.body.dispatchEvent(new Event(type, { bubbles: true }));
    document.body.dispatchEvent(new Event(type, { bubbles: true }));
    vi.advanceTimersByTime(2000);
    document.body.removeEventListener(type, page);
    expect(seen).toEqual(["run", "page", "page"]);
  },
);
