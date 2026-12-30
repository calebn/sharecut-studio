import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "../api";
import type { LinkStats } from "./callHealth";
import { CALL_HEALTH_MS, useCallHealthReport } from "./useCallHealthReport";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  apiFetch: vi.fn(),
}));

let received = 0;
const linkStats = async (): Promise<readonly LinkStats[]> => {
  received += 100;
  const stat = {
    type: "inbound-rtp",
    kind: "audio",
    packetsReceived: received,
  };
  return [
    { id: "p1", report: new Map([["a", stat]]) as unknown as RTCStatsReport },
  ];
};

describe("useCallHealthReport", () => {
  beforeEach(() => {
    received = 0;
    vi.useFakeTimers();
    vi.mocked(apiFetch).mockReset();
    vi.mocked(apiFetch).mockRejectedValue(new Error("offline"));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("reports every 2 s from the second reading, also after a report that failed", async () => {
    renderHook(() => useCallHealthReport("/p q", true, linkStats));
    await vi.advanceTimersByTimeAsync(CALL_HEALTH_MS);
    expect(apiFetch).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(2 * CALL_HEALTH_MS);
    expect(apiFetch).toHaveBeenCalledTimes(2);
    const first = vi.mocked(apiFetch).mock.calls[0];
    const path = first?.[1];
    const init = first?.[2];
    expect(path).toEqual({ host: "/api/record/call-health?path=%2Fp%20q" });
    expect(JSON.parse(init?.body as string)).toEqual({
      links: [{ id: "p1", delay_ms: null, lost: 0, concealed: 0 }],
    });
  });

  it("says nothing while there is no take, and stops when one ends", async () => {
    const view = renderHook(
      ({ active }) => useCallHealthReport("/p", active, linkStats),
      { initialProps: { active: false } },
    );
    await vi.advanceTimersByTimeAsync(3 * CALL_HEALTH_MS);
    expect(received).toBe(0);
    view.rerender({ active: true });
    await vi.advanceTimersByTimeAsync(2 * CALL_HEALTH_MS);
    view.rerender({ active: false });
    await vi.advanceTimersByTimeAsync(3 * CALL_HEALTH_MS);
    expect(apiFetch).toHaveBeenCalledTimes(1);
  });
});
