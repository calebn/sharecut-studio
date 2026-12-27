import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadTunnelStatus, TUNNEL_STATUS_TIMEOUT_MS } from "./tunnelStatus";

const STATUS = {
  schema: 1,
  state: "online",
  reason: null,
  reason_kind: null,
  relay_host: "relay.example.test",
  public_base_url: "https://share.example.test",
  share_count: 2,
  retry_at: null,
};

function abortable<T>(init?: RequestInit) {
  return new Promise<T>((_resolve, reject) => {
    init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
  });
}

describe("loadTunnelStatus", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("resolves with the parsed status when the server answers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(STATUS), { status: 200 })),
    );
    await expect(loadTunnelStatus()).resolves.toEqual(STATUS);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("rejects with a TimeoutError exactly at the limit when the server never answers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init?: RequestInit) => abortable<Response>(init)),
    );
    const pending = loadTunnelStatus();
    const outcome = vi.fn();
    pending.then(outcome, outcome);
    await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_TIMEOUT_MS - 1);
    expect(outcome).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(outcome).toHaveBeenCalledTimes(1);
    const error = await pending.catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(DOMException);
    expect(error).toMatchObject({ name: "TimeoutError" });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("times out when the body read never finishes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        const response = new Response("", { status: 200 });
        vi.spyOn(response, "json").mockImplementation(() =>
          abortable<unknown>(init),
        );
        return response;
      }),
    );
    const pending = loadTunnelStatus();
    const failure = expect(pending).rejects.toMatchObject({
      name: "TimeoutError",
    });
    await vi.advanceTimersByTimeAsync(TUNNEL_STATUS_TIMEOUT_MS - 1);
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    await failure;
    expect(vi.getTimerCount()).toBe(0);
  });
});
