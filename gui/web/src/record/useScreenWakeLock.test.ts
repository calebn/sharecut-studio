import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useScreenWakeLock } from "./useScreenWakeLock";

const releases: ReturnType<typeof vi.fn>[] = [];
const request = vi.fn(async () => {
  const release = vi.fn(async () => undefined);
  releases.push(release);
  return { release };
});
let visibility: DocumentVisibilityState = "visible";
const show = async (state: DocumentVisibilityState) => {
  visibility = state;
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
};

beforeEach(() => {
  releases.length = 0;
  request.mockClear();
  visibility = "visible";
  Object.defineProperty(navigator, "wakeLock", {
    configurable: true,
    value: { request },
  });
  vi.spyOn(document, "visibilityState", "get").mockImplementation(
    () => visibility,
  );
});

afterEach(() => {
  Reflect.deleteProperty(navigator, "wakeLock");
  vi.restoreAllMocks();
});

it("holds the screen while active, asks again in a page that comes back, and lets go", async () => {
  const { rerender } = renderHook(({ on }) => useScreenWakeLock(on), {
    initialProps: { on: false },
  });
  expect(request).not.toHaveBeenCalled();
  await act(async () => rerender({ on: true }));
  expect(request).toHaveBeenCalledTimes(1);
  await show("hidden");
  expect(request).toHaveBeenCalledTimes(1);
  await show("visible");
  expect(request).toHaveBeenCalledTimes(2);
  expect(releases[0]).toHaveBeenCalledTimes(1);
  expect(releases[1]).not.toHaveBeenCalled();
  await act(async () => rerender({ on: false }));
  expect(releases[1]).toHaveBeenCalledTimes(1);
  await show("visible");
  expect(request).toHaveBeenCalledTimes(2);
});
