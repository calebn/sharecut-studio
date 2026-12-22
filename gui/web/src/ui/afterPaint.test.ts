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

it("runs once when no frame is drawn", () => {
  vi.spyOn(window, "requestAnimationFrame").mockReturnValue(0);
  const run = vi.fn();
  afterPaint(run);
  vi.advanceTimersByTime(500);
  expect(run).toHaveBeenCalledTimes(1);
});

it("does not run after a cancel, before or after the frame", () => {
  const run = vi.fn();
  afterPaint(run)();
  const cancel = afterPaint(run);
  vi.advanceTimersToNextFrame();
  cancel();
  vi.advanceTimersByTime(500);
  expect(run).not.toHaveBeenCalled();
});
