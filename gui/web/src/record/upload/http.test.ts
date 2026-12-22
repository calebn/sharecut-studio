import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, ERROR_CODE_HEADER } from "../../utils/apiError";
import { guestRecordUploadTransport } from "./http";
import type { RecordUploadAck, RecordUploadPutArgs } from "./transport";

afterEach(() => {
  vi.unstubAllGlobals();
});

type RecordedFetchCall = {
  url: string;
  init: RequestInit | undefined;
  headers: Headers;
  bodyBytes: Uint8Array | null;
  bodyJson: Record<string, unknown> | null;
};

function sampleArgs(
  overrides: Partial<RecordUploadPutArgs> = {},
): RecordUploadPutArgs {
  return {
    takeIndex: 2,
    segmentIndex: 1,
    partSeq: 0,
    data: new Uint8Array([1, 2, 3, 4, 250, 251, 252, 253]),
    digest: "a".repeat(64),
    final: false,
    ...overrides,
  };
}

function sampleAck(overrides: Partial<RecordUploadAck> = {}): RecordUploadAck {
  return {
    acked: true,
    take_index: 2,
    participant_id: "p_guest",
    segment_index: 1,
    part_seq: 0,
    file_ack: false,
    landed: false,
    land_failed: false,
    ...overrides,
  };
}

function captureFetchCall(
  input: RequestInfo | URL,
  init?: RequestInit,
): RecordedFetchCall {
  const url =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.href
        : input.url;
  const headers = new Headers(init?.headers);
  let bodyBytes: Uint8Array | null = null;
  let bodyJson: Record<string, unknown> | null = null;
  if (init?.body instanceof Uint8Array) {
    bodyBytes = new Uint8Array(init.body);
  } else if (typeof init?.body === "string") {
    bodyJson = JSON.parse(init.body) as Record<string, unknown>;
  }
  return { url, init, headers, bodyBytes, bodyJson };
}

function jsonResponse(body: unknown, status = 200, code?: string): Response {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (code) {
    headers[ERROR_CODE_HEADER] = code;
  }
  return new Response(JSON.stringify(body), { status, headers });
}

describe("guestRecordUploadTransport", () => {
  it("omits X-Record-Lease when lease is undefined (recovery token auth)", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ segments: [] }));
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
    const fetchMock = vi.fn(async () => jsonResponse({ segments: [] }));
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

  it("uploads keeper final part via presign -> direct PUT -> commit with full metadata and isolated headers", async () => {
    const calls: RecordedFetchCall[] = [];
    const presignUrl =
      "https://bucket.example.com/rec-uploads/s1/keeper/p_guest/2/1/0-aaaa.part?X-Amz-Signature=sig";
    const objectKey = `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`;
    const ack = sampleAck({ file_ack: true, landed: true });

    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            headers: {
              "Content-Type": "application/octet-stream",
              "x-amz-acl": "private",
            },
            object_key: objectKey,
            expires_at_ms: Date.now() + 600_000,
          });
        }
        if (recorded.url === presignUrl) {
          return new Response(null, { status: 200 });
        }
        if (recorded.url.endsWith("/upload/commit")) {
          return jsonResponse(ack);
        }
        throw new Error(`Unexpected fetch: ${recorded.url}`);
      },
    );
    vi.stubGlobal("fetch", fetchMock);

    const rawPcm = new Uint8Array([10, 20, 30, 40, 50, 60, 70, 80]);
    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-abc",
    );
    const result = await transport.put(
      sampleArgs({
        data: rawPcm,
        final: true,
        fileSha256: "f".repeat(64),
        expectedParts: 3,
        joinOffsetMs: 1200,
        clippingRegions: [
          { startMs: 100, endMs: 250 },
          { startMs: 1500, endMs: 1800 },
        ],
        clippingTruncated: true,
      }),
    );

    expect(result).toEqual(ack);
    expect(calls).toHaveLength(3);

    // 1. Presign
    const [presignCall, putCall, commitCall] = calls;
    expect(presignCall?.url).toBe("/api/rec/live-tok/upload/presign");
    expect(presignCall?.init?.method).toBe("POST");
    expect(presignCall?.headers.get("X-Record-Participant")).toBe("p_guest");
    expect(presignCall?.headers.get("X-Record-Lease")).toBe("lease-abc");
    expect(presignCall?.headers.get("Content-Type")).toBe("application/json");
    expect(presignCall?.bodyJson).toEqual({
      take_index: 2,
      segment_index: 1,
      part_seq: 0,
      byte_length: rawPcm.byteLength,
      sha256: "a".repeat(64),
    });

    // 2. Direct PUT to object storage
    expect(putCall?.url).toBe(presignUrl);
    expect(putCall?.init?.method).toBe("PUT");
    expect(putCall?.init?.credentials).toBe("omit");
    expect(putCall?.headers.get("Content-Type")).toBe(
      "application/octet-stream",
    );
    expect(putCall?.headers.get("x-amz-acl")).toBe("private");
    expect(putCall?.headers.has("X-Record-Participant")).toBe(false);
    expect(putCall?.headers.has("X-Record-Lease")).toBe(false);
    expect(putCall?.headers.has("X-Podcast-Token")).toBe(false);
    expect(putCall?.bodyBytes).toEqual(rawPcm);

    // 3. Commit
    expect(commitCall?.url).toBe("/api/rec/live-tok/upload/commit");
    expect(commitCall?.init?.method).toBe("POST");
    expect(commitCall?.headers.get("X-Record-Participant")).toBe("p_guest");
    expect(commitCall?.headers.get("X-Record-Lease")).toBe("lease-abc");
    expect(commitCall?.headers.get("Content-Type")).toBe("application/json");
    expect(commitCall?.bodyJson).toEqual({
      object_key: objectKey,
      take_index: 2,
      segment_index: 1,
      part_seq: 0,
      sha256: "a".repeat(64),
      final: true,
      file_sha256: "f".repeat(64),
      expected_parts: 3,
      join_offset_ms: 1200,
      clipping: "100-250,1500-1800",
      clipping_truncated: true,
    });
  });

  it("uploads room_tone via presign -> direct PUT -> commit with kind=room_tone", async () => {
    const calls: RecordedFetchCall[] = [];
    const presignUrl = "https://bucket.example.com/room-tone.part";
    const objectKey = `rec-uploads/s1/room_tone/p_guest/0/0/0-${"b".repeat(16)}.part`;
    const ack = sampleAck({ take_index: 0, segment_index: 0, file_ack: true });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            headers: { "Content-Type": "application/octet-stream" },
            object_key: objectKey,
          });
        }
        if (recorded.url === presignUrl) {
          return new Response(null, { status: 200 });
        }
        return jsonResponse(ack);
      }),
    );

    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-rt",
    );
    const result = await transport.put(
      sampleArgs({
        takeIndex: 0,
        segmentIndex: 0,
        digest: "b".repeat(64),
        kind: "room_tone",
        final: true,
        fileSha256: "e".repeat(64),
        expectedParts: 1,
      }),
    );

    expect(result).toEqual(ack);
    expect(calls).toHaveLength(3);
    expect(calls[0]?.bodyJson).toMatchObject({ kind: "room_tone" });
    expect(calls[1]?.init?.credentials).toBe("omit");
    expect(calls[2]?.bodyJson).toMatchObject({
      object_key: objectKey,
      kind: "room_tone",
      final: true,
    });
  });

  it("uploads recovery part via presign -> direct PUT -> commit without X-Record-Lease", async () => {
    const calls: RecordedFetchCall[] = [];
    const presignUrl = "https://bucket.example.com/recovery.part";
    const objectKey = `rec-uploads/s1/keeper/p_guest/0/0/1-${"c".repeat(16)}.part`;
    const ack = sampleAck({ take_index: 0, segment_index: 0, part_seq: 1 });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            headers: { "Content-Type": "application/octet-stream" },
            object_key: objectKey,
          });
        }
        if (recorded.url === presignUrl) {
          return new Response(null, { status: 204 });
        }
        return jsonResponse(ack);
      }),
    );

    const transport = guestRecordUploadTransport("recover-tok", "p_guest");
    const result = await transport.put(
      sampleArgs({ takeIndex: 0, segmentIndex: 0, partSeq: 1 }),
    );

    expect(result).toEqual(ack);
    expect(calls).toHaveLength(3);
    expect(calls[0]?.headers.get("X-Record-Participant")).toBe("p_guest");
    expect(calls[0]?.headers.has("X-Record-Lease")).toBe(false);
    expect(calls[1]?.headers.has("X-Record-Participant")).toBe(false);
    expect(calls[1]?.headers.has("X-Record-Lease")).toBe(false);
    expect(calls[2]?.headers.get("X-Record-Participant")).toBe("p_guest");
    expect(calls[2]?.headers.has("X-Record-Lease")).toBe(false);
  });

  it("falls back to relay POST when presign returns mode=relay without calling PUT or commit", async () => {
    const calls: RecordedFetchCall[] = [];
    const ack = sampleAck();
    const rawPcm = new Uint8Array([9, 8, 7, 6, 5, 4]);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({ mode: "relay" });
        }
        if (recorded.url.startsWith("/api/rec/live-tok/upload?")) {
          return jsonResponse(ack);
        }
        throw new Error(`Unexpected fetch: ${recorded.url}`);
      }),
    );

    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-1",
    );
    const result = await transport.put(sampleArgs({ data: rawPcm }));

    expect(result).toEqual(ack);
    expect(calls).toHaveLength(2);
    expect(calls[0]?.url).toBe("/api/rec/live-tok/upload/presign");
    expect(calls[1]?.url).toContain("/api/rec/live-tok/upload?");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(calls[1]?.headers.get("X-Record-Participant")).toBe("p_guest");
    expect(calls[1]?.headers.get("X-Record-Lease")).toBe("lease-1");
    expect(calls[1]?.bodyBytes).toEqual(rawPcm);
  });

  it("falls back to relay on direct PUT TypeError (CORS/network) without permanently disabling direct mode", async () => {
    const calls: RecordedFetchCall[] = [];
    const presignUrl = "https://bucket.example.com/part.bin";
    const objectKey = `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`;
    let putAttempts = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            headers: { "Content-Type": "application/octet-stream" },
            object_key: objectKey,
          });
        }
        if (recorded.url === presignUrl) {
          putAttempts += 1;
          if (putAttempts === 1) {
            throw new TypeError("Failed to fetch");
          }
          return new Response(null, { status: 200 });
        }
        if (recorded.url.endsWith("/upload/commit")) {
          return jsonResponse(sampleAck({ part_seq: 1 }));
        }
        if (recorded.url.startsWith("/api/rec/live-tok/upload?")) {
          return jsonResponse(sampleAck({ part_seq: 0 }));
        }
        throw new Error(`Unexpected fetch: ${recorded.url}`);
      }),
    );

    const rawPcm = new Uint8Array([11, 22, 33, 44]);
    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-1",
    );

    // Part 0: PUT fails with TypeError -> falls back to relay with intact bytes.
    const res0 = await transport.put(sampleArgs({ partSeq: 0, data: rawPcm }));
    expect(res0.part_seq).toBe(0);
    expect(calls.map((c) => c.url)).toEqual([
      "/api/rec/live-tok/upload/presign",
      presignUrl,
      expect.stringContaining("/api/rec/live-tok/upload?"),
    ]);
    expect(calls[2]?.bodyBytes).toEqual(rawPcm);

    // Part 1: direct mode is attempted again and succeeds via presign -> PUT -> commit.
    calls.length = 0;
    const res1 = await transport.put(sampleArgs({ partSeq: 1, data: rawPcm }));
    expect(res1.part_seq).toBe(1);
    expect(calls.map((c) => c.url)).toEqual([
      "/api/rec/live-tok/upload/presign",
      presignUrl,
      "/api/rec/live-tok/upload/commit",
    ]);
  });

  it.each([403, 500, 503])(
    "falls back to relay when direct PUT returns HTTP %i",
    async (status) => {
      const calls: RecordedFetchCall[] = [];
      const presignUrl = "https://bucket.example.com/part.bin";
      const objectKey = `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`;
      const rawPcm = new Uint8Array([1, 3, 5, 7]);

      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const recorded = captureFetchCall(input, init);
          calls.push(recorded);
          if (recorded.url.endsWith("/upload/presign")) {
            return jsonResponse({
              mode: "direct",
              url: presignUrl,
              headers: { "Content-Type": "application/octet-stream" },
              object_key: objectKey,
            });
          }
          if (recorded.url === presignUrl) {
            return new Response("put rejected", { status });
          }
          if (recorded.url.startsWith("/api/rec/live-tok/upload?")) {
            return jsonResponse(sampleAck());
          }
          throw new Error(`Unexpected fetch: ${recorded.url}`);
        }),
      );

      const transport = guestRecordUploadTransport(
        "live-tok",
        "p_guest",
        "lease-1",
      );
      const res = await transport.put(sampleArgs({ data: rawPcm }));

      expect(res.acked).toBe(true);
      expect(calls.map((c) => c.url)).toEqual([
        "/api/rec/live-tok/upload/presign",
        presignUrl,
        expect.stringContaining("/api/rec/live-tok/upload?"),
      ]);
      expect(calls[2]?.bodyBytes).toEqual(rawPcm);
    },
  );

  it.each([
    [404, "record_upload_object_missing"],
    [409, "direct_upload_unavailable"],
  ] as const)(
    "falls back to relay when commit returns %i (%s)",
    async (status, code) => {
      const calls: RecordedFetchCall[] = [];
      const presignUrl = "https://bucket.example.com/part.bin";
      const objectKey = `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`;
      const rawPcm = new Uint8Array([2, 4, 6, 8]);

      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const recorded = captureFetchCall(input, init);
          calls.push(recorded);
          if (recorded.url.endsWith("/upload/presign")) {
            return jsonResponse({
              mode: "direct",
              url: presignUrl,
              headers: { "Content-Type": "application/octet-stream" },
              object_key: objectKey,
            });
          }
          if (recorded.url === presignUrl) {
            return new Response(null, { status: 200 });
          }
          if (recorded.url.endsWith("/upload/commit")) {
            return jsonResponse({ detail: code }, status, code);
          }
          if (recorded.url.startsWith("/api/rec/live-tok/upload?")) {
            return jsonResponse(sampleAck());
          }
          throw new Error(`Unexpected fetch: ${recorded.url}`);
        }),
      );

      const transport = guestRecordUploadTransport(
        "live-tok",
        "p_guest",
        "lease-1",
      );
      const res = await transport.put(sampleArgs({ data: rawPcm }));

      expect(res.acked).toBe(true);
      expect(calls.map((c) => c.url)).toEqual([
        "/api/rec/live-tok/upload/presign",
        presignUrl,
        "/api/rec/live-tok/upload/commit",
        expect.stringContaining("/api/rec/live-tok/upload?"),
      ]);
      expect(calls[3]?.bodyBytes).toEqual(rawPcm);
    },
  );

  it.each([
    [403, "record_consent_required"],
    [413, "payload_too_large"],
  ] as const)(
    "rethrows permanent presign error (%i %s) without falling back to relay",
    async (status, code) => {
      const calls: RecordedFetchCall[] = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          calls.push(captureFetchCall(input, init));
          return jsonResponse({ detail: code }, status, code);
        }),
      );

      const transport = guestRecordUploadTransport(
        "live-tok",
        "p_guest",
        "lease-1",
      );
      await expect(transport.put(sampleArgs())).rejects.toMatchObject({
        name: "ApiError",
        status,
        code,
      });
      expect(calls).toHaveLength(1);
      expect(calls[0]?.url).toBe("/api/rec/live-tok/upload/presign");
    },
  );

  it("sends the next attempt through the relay after a direct PUT timed out", async () => {
    const presignUrl = "https://bucket.example.com/stuck.part";
    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const { url } = captureFetchCall(input, init);
        urls.push(url);
        if (url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            object_key: "rec-uploads/stuck.part",
          });
        }
        if (url === presignUrl) {
          return new Promise<Response>((_, reject) => {
            init?.signal?.addEventListener("abort", () =>
              reject(init.signal?.reason),
            );
          });
        }
        return jsonResponse(sampleAck());
      }),
    );
    const transport = guestRecordUploadTransport("live-tok", "p_guest");
    const controller = new AbortController();
    const first = transport.put(sampleArgs({ signal: controller.signal }));
    await vi.waitFor(() => expect(urls).toContain(presignUrl));
    controller.abort(new DOMException("late", "TimeoutError"));
    await expect(first).rejects.toMatchObject({ name: "TimeoutError" });

    urls.length = 0;
    await transport.put(sampleArgs());

    expect(urls).toEqual([expect.stringContaining("/upload?")]);
  });

  it("rethrows non-fallback commit error (e.g. 400 hash mismatch) without falling back to relay", async () => {
    const calls: RecordedFetchCall[] = [];
    const presignUrl = "https://bucket.example.com/part.bin";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const recorded = captureFetchCall(input, init);
        calls.push(recorded);
        if (recorded.url.endsWith("/upload/presign")) {
          return jsonResponse({
            mode: "direct",
            url: presignUrl,
            headers: { "Content-Type": "application/octet-stream" },
            object_key: `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`,
          });
        }
        if (recorded.url === presignUrl) {
          return new Response(null, { status: 200 });
        }
        return jsonResponse(
          { detail: "sha256 mismatch" },
          400,
          "record_upload_refused",
        );
      }),
    );

    const transport = guestRecordUploadTransport(
      "live-tok",
      "p_guest",
      "lease-1",
    );
    await expect(transport.put(sampleArgs())).rejects.toBeInstanceOf(ApiError);
    expect(calls.map((c) => c.url)).toEqual([
      "/api/rec/live-tok/upload/presign",
      presignUrl,
      "/api/rec/live-tok/upload/commit",
    ]);
  });

  it.each(["presign", "put", "commit"] as const)(
    "rethrows AbortError during %s without falling back to relay",
    async (stage) => {
      const calls: RecordedFetchCall[] = [];
      const controller = new AbortController();
      const presignUrl = "https://bucket.example.com/part.bin";

      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const recorded = captureFetchCall(input, init);
          calls.push(recorded);
          if (recorded.url.endsWith("/upload/presign")) {
            if (stage === "presign") {
              controller.abort();
              throw new DOMException("Aborted", "AbortError");
            }
            return jsonResponse({
              mode: "direct",
              url: presignUrl,
              headers: { "Content-Type": "application/octet-stream" },
              object_key: `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`,
            });
          }
          if (recorded.url === presignUrl) {
            if (stage === "put") {
              controller.abort();
              throw new DOMException("Aborted", "AbortError");
            }
            return new Response(null, { status: 200 });
          }
          if (recorded.url.endsWith("/upload/commit")) {
            controller.abort();
            throw new DOMException("Aborted", "AbortError");
          }
          throw new Error(`Unexpected fetch: ${recorded.url}`);
        }),
      );

      const transport = guestRecordUploadTransport(
        "live-tok",
        "p_guest",
        "lease-1",
      );
      await expect(
        transport.put(sampleArgs({ signal: controller.signal })),
      ).rejects.toMatchObject({ name: "AbortError" });

      const expectedCount = stage === "presign" ? 1 : stage === "put" ? 2 : 3;
      expect(calls).toHaveLength(expectedCount);
      expect(calls.some((c) => c.url.includes("/upload?"))).toBe(false);
    },
  );

  it.each([
    [404, "record_upload_object_missing"],
    [409, "direct_upload_unavailable"],
  ] as const)(
    "throws AbortError without relay fallback if signal aborts during %i (%s) commit response",
    async (status, code) => {
      const calls: RecordedFetchCall[] = [];
      const controller = new AbortController();
      const presignUrl = "https://bucket.example.com/part.bin";

      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const recorded = captureFetchCall(input, init);
          calls.push(recorded);
          if (recorded.url.endsWith("/upload/presign")) {
            return jsonResponse({
              mode: "direct",
              url: presignUrl,
              headers: { "Content-Type": "application/octet-stream" },
              object_key: `rec-uploads/s1/keeper/p_guest/2/1/0-${"a".repeat(16)}.part`,
            });
          }
          if (recorded.url === presignUrl) {
            return new Response(null, { status: 200 });
          }
          if (recorded.url.endsWith("/upload/commit")) {
            controller.abort();
            return jsonResponse({ detail: code }, status, code);
          }
          throw new Error(`Unexpected fetch: ${recorded.url}`);
        }),
      );

      const transport = guestRecordUploadTransport(
        "live-tok",
        "p_guest",
        "lease-1",
      );
      await expect(
        transport.put(sampleArgs({ signal: controller.signal })),
      ).rejects.toMatchObject({ name: "AbortError" });

      expect(calls.map((c) => c.url)).toEqual([
        "/api/rec/live-tok/upload/presign",
        presignUrl,
        "/api/rec/live-tok/upload/commit",
      ]);
      expect(calls.some((c) => c.url.includes("/upload?"))).toBe(false);
    },
  );
});
