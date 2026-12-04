import { afterEach, describe, expect, it, vi } from "vitest";
import { guestRecordUploadTransport } from "./http";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("guestRecordUploadTransport", () => {
  it("omits X-Record-Lease when lease is undefined (recovery token auth)", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(JSON.stringify({ segments: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const transport = guestRecordUploadTransport("recover-tok", "p_guest");
    await transport.status();

    expect(fetchMock).toHaveBeenCalledOnce();
    const init = (
      fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    )[1];
    const hdrs = new Headers(init?.headers);
    expect(hdrs.get("X-Record-Participant")).toBe("p_guest");
    expect(hdrs.has("X-Record-Lease")).toBe(false);
  });

  it("includes X-Record-Lease when a live-room lease is provided", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(JSON.stringify({ segments: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-123",
    );
    await transport.status();

    expect(fetchMock).toHaveBeenCalledOnce();
    const init = (
      fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    )[1];
    const hdrs = new Headers(init?.headers);
    expect(hdrs.get("X-Record-Participant")).toBe("p_guest");
    expect(hdrs.get("X-Record-Lease")).toBe("lease-123");
  });
});
