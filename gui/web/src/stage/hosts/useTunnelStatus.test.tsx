import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TUNNEL_STATUS_TIMEOUT_MS } from "../../api/tunnelStatus";
import type { TunnelState } from "../../types/tunnel";
import { TUNNEL_STATUS_POLL_MS, useTunnelStatus } from "./useTunnelStatus";

function reply(state: TunnelState) {
  return {
    ok: true,
    json: async () => ({
      schema: 1,
      state,
      reason: null,
      reason_kind: null,
      relay_host: "relay.example.test",
      public_base_url: "https://share.example.test",
      share_count: 2,
      retry_at: null,
    }),
  };
}

describe("useTunnelStatus", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("follows Online, Reconnecting, then Offline as the tunnel drops and gives up", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(reply("online"))
      .mockResolvedValueOnce(reply("reconnecting"))
      .mockResolvedValue(reply("offline"));
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useTunnelStatus(true));
    expect(result.current).toEqual({ status: null, unreadable: false });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status?.state).toBe("online");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/tunnel/status",
      expect.anything(),
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS);
    });
    expect(result.current.status?.state).toBe("reconnecting");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS);
    });
    expect(result.current.status?.state).toBe("offline");
  });

  it("does not fetch while disabled and clears a stale answer when turned off", async () => {
    const fetchMock = vi.fn().mockResolvedValue(reply("online"));
    vi.stubGlobal("fetch", fetchMock);

    const { result, rerender } = renderHook(
      ({ enabled }) => useTunnelStatus(enabled),
      { initialProps: { enabled: false } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS * 2);
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(result.current).toEqual({ status: null, unreadable: false });

    rerender({ enabled: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status?.state).toBe("online");

    rerender({ enabled: false });
    expect(result.current).toEqual({ status: null, unreadable: false });
    const calls = fetchMock.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS * 2);
    });
    expect(fetchMock.mock.calls.length).toBe(calls);
  });

  const failure = {
    ok: false,
    status: 500,
    text: async () => "",
    json: async () => ({}),
  };

  const poll = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS);
    });

  it("reports unreadable at once when the first read fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(failure));
    const { result } = renderHook(() => useTunnelStatus(true));
    expect(result.current).toEqual({ status: null, unreadable: false });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current).toEqual({ status: null, unreadable: true });
  });

  it("keeps the last status for one failed poll, then reports unreadable on the second", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(reply("online")).mockResolvedValue(failure),
    );
    const { result } = renderHook(() => useTunnelStatus(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status?.state).toBe("online");
    await poll();
    expect(result.current.status?.state).toBe("online");
    expect(result.current.unreadable).toBe(false);
    await poll();
    expect(result.current).toEqual({ status: null, unreadable: true });
  });

  it("counts only consecutive failures", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(reply("online"))
        .mockResolvedValueOnce(failure)
        .mockResolvedValueOnce(reply("online"))
        .mockResolvedValueOnce(failure)
        .mockResolvedValue(reply("online")),
    );
    const { result } = renderHook(() => useTunnelStatus(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await poll();
    await poll();
    await poll();
    expect(result.current.status?.state).toBe("online");
    expect(result.current.unreadable).toBe(false);
  });

  it("clears unreadable on the next good answer", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(failure)
        .mockResolvedValueOnce(reply("reconnecting")),
    );
    const { result } = renderHook(() => useTunnelStatus(true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.unreadable).toBe(true);
    await poll();
    expect(result.current.status?.state).toBe("reconnecting");
    expect(result.current.unreadable).toBe(false);
  });

  it("is not unreadable while disabled", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(failure));
    const { result, rerender } = renderHook(
      ({ enabled }) => useTunnelStatus(enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.unreadable).toBe(true);
    rerender({ enabled: false });
    expect(result.current).toEqual({ status: null, unreadable: false });
  });

  it("starts a fresh read after reenable and ignores the retired poll", async () => {
    let oldReply!: (value: ReturnType<typeof reply>) => void;
    let newReply!: (value: ReturnType<typeof reply>) => void;
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(reply("online"))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            oldReply = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            newReply = resolve;
          }),
      );
    vi.stubGlobal("fetch", fetchMock);
    const { result, rerender } = renderHook(
      ({ enabled }) => useTunnelStatus(enabled),
      { initialProps: { enabled: true } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.status?.state).toBe("online");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS);
    });
    rerender({ enabled: false });
    rerender({ enabled: true });
    expect(result.current).toEqual({ status: null, unreadable: false });
    await act(async () => {
      oldReply(reply("offline"));
    });
    expect(result.current).toEqual({ status: null, unreadable: false });
    await act(async () => {
      newReply(reply("reconnecting"));
    });
    expect(result.current.status?.state).toBe("reconnecting");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("keeps the read limit above 1 s and below the poll interval", () => {
    expect(TUNNEL_STATUS_TIMEOUT_MS).toBeGreaterThanOrEqual(1000);
    expect(TUNNEL_STATUS_TIMEOUT_MS).toBeLessThan(TUNNEL_STATUS_POLL_MS);
  });

  describe("when a read never answers", () => {
    const hangingFetch = (answers: ReturnType<typeof reply>[]) => {
      const queue = [...answers];
      return vi.fn((_url: string, init?: RequestInit) => {
        const next = queue.shift();
        if (next) return Promise.resolve(next);
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () =>
            reject(init.signal?.reason),
          );
        });
      });
    };

    it("reports unreadable once the timeout passes on a first hung read, and not before", async () => {
      vi.stubGlobal("fetch", hangingFetch([]));
      const { result } = renderHook(() => useTunnelStatus(true));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_TIMEOUT_MS - 1);
      });
      expect(result.current).toEqual({ status: null, unreadable: false });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(result.current).toEqual({ status: null, unreadable: true });
    });

    it("keeps the last status through a hung poll until the timeout, then follows the one-miss grace", async () => {
      vi.stubGlobal("fetch", hangingFetch([reply("online")]));
      const { result } = renderHook(() => useTunnelStatus(true));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(result.current.status?.state).toBe("online");

      await act(async () => {
        await vi.advanceTimersByTimeAsync(
          TUNNEL_STATUS_POLL_MS + TUNNEL_STATUS_TIMEOUT_MS - 1,
        );
      });
      expect(result.current.status?.state).toBe("online");
      expect(result.current.unreadable).toBe(false);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(result.current.status?.state).toBe("online");
      expect(result.current.unreadable).toBe(false);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_POLL_MS - 1);
      });
      expect(result.current.unreadable).toBe(false);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(result.current).toEqual({ status: null, unreadable: true });
    });
  });
});
