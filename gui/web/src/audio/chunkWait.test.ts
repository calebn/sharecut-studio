import { describe, expect, it } from "vitest";
import { ApiError } from "../utils/apiError";
import { waitDelayMs, waitReason } from "./chunkWait";

const causeOf = (error: unknown, online = true) =>
  waitReason(error, online, "network_error")?.cause ?? null;

describe("waitReason", () => {
  it("names why a chunk can be asked for again", () => {
    const offline = { detail: "host offline" };
    const paused = { detail: "sharing paused" };
    expect(causeOf(new ApiError("x", null, 503, null, offline))).toBe("host");
    expect(causeOf(new ApiError("x", null, 503, null, paused))).toBe("paused");
    expect(causeOf(new ApiError("x", null, 504))).toBe("host");
    expect(causeOf(new ApiError("x", "rate_limited", 429))).toBe("busy");
    expect(causeOf(new ApiError("x", "network_error"))).toBe("server");
    expect(causeOf(new ApiError("x", "network_error"), false)).toBe("device");
  });

  it("calls a busy project busy, not a host that is away", () => {
    const busy = new ApiError("x", "project_busy", 503);
    expect(causeOf(busy)).toBe("busy");
  });

  it("is final for a refused, gone or broken chunk", () => {
    for (const status of [401, 403, 404, 410, 500])
      expect(causeOf(new ApiError("x", null, status))).toBeNull();
    expect(causeOf(new Error("decode"))).toBeNull();
  });

  it("backs off to 30 s and never asks before Retry-After", () => {
    const host = { cause: "host", retryAfterSec: null } as const;
    expect([0, 1, 9].map((n) => waitDelayMs(host, n, () => 0))).toEqual([
      2000, 4000, 30000,
    ]);
    const paused = { cause: "paused", retryAfterSec: 3600 } as const;
    expect(waitDelayMs(paused, 0, () => 0)).toBe(3_600_000);
  });
});
