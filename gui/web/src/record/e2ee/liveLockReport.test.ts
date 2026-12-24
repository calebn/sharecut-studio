import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HELLO_KEEPALIVE_MS } from "../monitor/liveKeys";
import { useLiveLockReport } from "./liveLockReport";
import type { LiveE2eeLock } from "./liveSetup";

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

type Props = { lock: LiveE2eeLock | null; active: boolean };

describe("a page that can't hear the room tells the host (#6557)", () => {
  it("says why at once and as often as a hello, while it can't", () => {
    const send = vi.fn(() => true);
    const { rerender, unmount } = renderHook(
      ({ lock, active }: Props) => useLiveLockReport(lock, active, send),
      { initialProps: { lock: "unsupported", active: true } as Props },
    );
    expect(send).toHaveBeenCalledWith({ kind: "cant", reason: "unsupported" });
    vi.advanceTimersByTime(HELLO_KEEPALIVE_MS * 2);
    expect(send).toHaveBeenCalledTimes(3);
    // A new reason is said at once.
    rerender({ lock: "no-link-keys", active: true });
    expect(send).toHaveBeenLastCalledWith({
      kind: "cant",
      reason: "no-link-keys",
    });
    unmount();
    const before = send.mock.calls.length;
    vi.advanceTimersByTime(HELLO_KEEPALIVE_MS * 2);
    expect(send).toHaveBeenCalledTimes(before);
  });

  it("says nothing before it is in the room, or when it can hear", () => {
    const send = vi.fn(() => true);
    const { rerender } = renderHook(
      ({ lock, active }: Props) => useLiveLockReport(lock, active, send),
      { initialProps: { lock: "unsupported", active: false } as Props },
    );
    rerender({ lock: null, active: true });
    vi.advanceTimersByTime(HELLO_KEEPALIVE_MS * 2);
    expect(send).not.toHaveBeenCalled();
    rerender({ lock: "unsupported", active: true });
    expect(send).toHaveBeenCalledTimes(1);
    rerender({ lock: null, active: true });
    vi.advanceTimersByTime(HELLO_KEEPALIVE_MS * 2);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("sends on the sender the latest render committed", () => {
    const first = vi.fn(() => true);
    const second = vi.fn(() => true);
    const { rerender } = renderHook(
      ({ send }: { send: typeof first }) =>
        useLiveLockReport("unsupported", true, send),
      { initialProps: { send: first } },
    );
    rerender({ send: second });
    vi.advanceTimersByTime(HELLO_KEEPALIVE_MS);
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);
  });
});
