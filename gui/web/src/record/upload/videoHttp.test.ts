import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, ERROR_CODE_HEADER } from "../../utils/apiError";
import {
  guestVideoTransport,
  storeVideoPart,
  type VideoAuth,
  VideoAuthMissingError,
  VideoPartRefusedError,
  type VideoPresignBody,
} from "./videoHttp";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const TOKEN = "tok-secret";

const SHA = "a".repeat(64);

const body: VideoPresignBody = {
  take_index: 1,
  segment_index: 2,
  sha256: SHA,
  declared_bytes: 3,
  start_session_sec: 4,
  duration_sec: 5,
  rung_id: "1080p30",
  parts: [],
};

const part = {
  n: 1,
  url: "https://bucket.example/key?sig=hidden",
  content_length: 3,
  headers: { "x-amz-checksum-sha256": "abc", "Content-Length": "3" },
};

function stubFetch(
  answer: (url: string, init: RequestInit) => Response | Promise<Response>,
) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fetch = vi.fn((url: string, init: RequestInit) => {
    calls.push({ url, init });
    return Promise.resolve(answer(url, init));
  });
  vi.stubGlobal("fetch", fetch);
  return calls;
}

const json = (value: unknown, status = 200, headers?: HeadersInit) =>
  new Response(JSON.stringify(value), { status, headers });

const hang = (_url: string, init: RequestInit) =>
  new Promise<Response>((_resolve, reject) => {
    init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
  });

const live = () => new AbortController().signal;

const auth = (): VideoAuth => ({ participantId: "p_1", lease: "lease-hidden" });

describe("storeVideoPart", () => {
  it("puts the raw part into this computer's server, with its ticket in a header", async () => {
    const calls = stubFetch(() => json({ stored: true }));
    const bytes = new Uint8Array([1, 2]);
    await storeVideoPart(
      "/shows/tea party.sharecut",
      "ticket-hidden",
      bytes,
      live(),
    );
    const { url, init } = calls[0]!;
    expect(url).toBe(
      "/api/record/video/part?path=%2Fshows%2Ftea%20party.sharecut",
    );
    expect(init.method).toBe("PUT");
    expect(new Headers(init.headers).get("X-Record-Video-Ticket")).toBe(
      "ticket-hidden",
    );
    // The part itself: a copy would hold another 16 MiB for each guest.
    expect(init.body).toBe(bytes);
  });

  it("throws the server's refusal with its code", async () => {
    stubFetch(() =>
      json({ detail: "full" }, 507, { [ERROR_CODE_HEADER]: "disk_full" }),
    );
    await expect(
      storeVideoPart("/show", "t", new Uint8Array(1), live()),
    ).rejects.toMatchObject({ code: "disk_full", status: 507 });
  });
});

describe("guestVideoTransport", () => {
  it("posts presign and complete with the lease read at each request", async () => {
    let lease = "one";
    const calls = stubFetch((url) =>
      url.endsWith("presign")
        ? json({ mode: "unavailable" })
        : json({ state: "uploaded" }, 202),
    );
    const transport = guestVideoTransport(TOKEN, () => ({
      participantId: "p_1",
      lease,
    }));
    expect(await transport.presign(body, live())).toEqual({
      mode: "unavailable",
    });
    lease = "two";
    const done = { take_index: 1, segment_index: 2, sha256: SHA };
    expect(await transport.complete(done, live())).toEqual({
      state: "uploaded",
    });

    expect(calls.map((c) => [c.url, c.init.method])).toEqual([
      [`/api/rec/${TOKEN}/video/segments/presign`, "POST"],
      [`/api/rec/${TOKEN}/video/segments/complete`, "POST"],
    ]);
    expect(calls.map((c) => JSON.parse(c.init.body as string))).toEqual([
      body,
      done,
    ]);
    expect(
      calls.map((c) => Object.fromEntries(new Headers(c.init.headers))),
    ).toEqual(
      ["one", "two"].map((value) => ({
        "content-type": "application/json",
        "x-record-participant": "p_1",
        "x-record-lease": value,
      })),
    );
  });

  it("omits sha256 on the wire when presigning an open segment", async () => {
    const calls = stubFetch(() => json({ mode: "unavailable" }));
    const transport = guestVideoTransport(TOKEN, auth);
    const { sha256: _ignored, ...openBase } = body;
    await transport.presign(openBase, live());
    await transport.presign({ ...openBase, sha256: null }, live());
    expect(calls).toHaveLength(2);
    for (const call of calls) {
      const parsed = JSON.parse(call.init.body as string) as Record<
        string,
        unknown
      >;
      expect(parsed).toEqual(openBase);
      expect(Object.hasOwn(parsed, "sha256")).toBe(false);
    }
  });

  it("gets the status with the lease headers and times out at 30 seconds", async () => {
    const calls = stubFetch(() => json({ segments: [] }));
    const transport = guestVideoTransport(TOKEN, auth);
    expect(await transport.status(live())).toEqual({ segments: [] });
    expect(calls.map((c) => [c.url, c.init.method ?? "GET"])).toEqual([
      [`/api/rec/${TOKEN}/video/segments`, "GET"],
    ]);
    expect(calls[0]!.init.body).toBeUndefined();
    expect(Object.fromEntries(new Headers(calls[0]!.init.headers))).toEqual({
      "x-record-participant": "p_1",
      "x-record-lease": "lease-hidden",
    });
    await expect(
      guestVideoTransport(TOKEN, () => null).status(live()),
    ).rejects.toBeInstanceOf(VideoAuthMissingError);

    vi.useFakeTimers();
    stubFetch(hang);
    const settled: string[] = [];
    void transport.status(live()).catch((err: Error) => {
      settled.push(err.name);
    });
    await vi.advanceTimersByTimeAsync(29_999);
    expect(settled).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toEqual(["TimeoutError"]);
  });

  it("makes no request without a lease", async () => {
    const calls = stubFetch(() => json({}));
    const transport = guestVideoTransport(TOKEN, () => null);
    await expect(transport.presign(body, live())).rejects.toBeInstanceOf(
      VideoAuthMissingError,
    );
    await expect(
      transport.complete(
        { take_index: 1, segment_index: 2, sha256: SHA },
        live(),
      ),
    ).rejects.toBeInstanceOf(VideoAuthMissingError);
    expect(calls).toEqual([]);
  });

  it("puts exactly the returned headers with no credentials or lease", async () => {
    const calls = stubFetch(() => new Response(null, { status: 200 }));
    const bytes = new Uint8Array([1, 2, 3]);
    await guestVideoTransport(TOKEN, auth).putPart(part, bytes, 1000, live());
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(part.url);
    expect(calls[0]!.init.method).toBe("PUT");
    expect(calls[0]!.init.credentials).toBe("omit");
    expect(calls[0]!.init.headers).toEqual(part.headers);
    expect(calls[0]!.init.body).toEqual(bytes);
  });

  it("maps a PUT 4xx to a refusal and other PUT failures to a plain error", async () => {
    const put = () =>
      guestVideoTransport(TOKEN, auth)
        .putPart(part, new Uint8Array(3), 1000, live())
        .then(
          () => null,
          (err: Error) => err,
        );
    for (const status of [400, 403, 404]) {
      stubFetch(() => new Response("x", { status }));
      const error = await put();
      expect(error).toBeInstanceOf(VideoPartRefusedError);
      expect((error as VideoPartRefusedError).status).toBe(status);
      expect(error?.message).not.toMatch(/bucket|hidden|secret/);
    }
    for (const status of [408, 429, 500]) {
      stubFetch(() => new Response("x", { status }));
      const error = await put();
      expect(error?.constructor).toBe(Error);
      expect(error?.message).not.toMatch(/bucket|hidden|secret/);
    }
    vi.stubGlobal("fetch", () =>
      Promise.reject(new TypeError(`Failed to fetch ${part.url}`)),
    );
    const error = await put();
    expect(error?.constructor).toBe(Error);
    expect(error?.message).not.toMatch(/bucket|hidden|secret/);
  });

  it("keeps the server code on a refused control request", async () => {
    stubFetch(() =>
      json({ detail: "gone" }, 409, {
        [ERROR_CODE_HEADER]: "take_discarded",
      }),
    );
    const error = await guestVideoTransport(TOKEN, auth)
      .presign(body, live())
      .catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("take_discarded");
    expect((error as ApiError).message).not.toMatch(/hidden|secret/);
  });

  it("times out a hung control request at 30 seconds and a hung PUT at its limit", async () => {
    vi.useFakeTimers();
    stubFetch(hang);
    const transport = guestVideoTransport(TOKEN, auth);
    const settled: string[] = [];
    const watch = (name: string, work: Promise<unknown>) =>
      work.catch((err: Error) => {
        settled.push(`${name}:${err.name}`);
        expect(err.message).not.toMatch(/bucket|hidden|secret/);
      });
    void watch("control", transport.presign(body, live()));
    void watch(
      "put",
      transport.putPart(part, new Uint8Array(3), 180_000, live()),
    );
    await vi.advanceTimersByTimeAsync(29_999);
    expect(settled).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toEqual(["control:TimeoutError"]);
    await vi.advanceTimersByTimeAsync(150_000);
    expect(settled).toEqual(["control:TimeoutError", "put:TimeoutError"]);
  });

  it("passes the caller's abort reason through", async () => {
    stubFetch(hang);
    const controller = new AbortController();
    const reason = new Error("preempted");
    const work = guestVideoTransport(TOKEN, auth).putPart(
      part,
      new Uint8Array(3),
      1000,
      controller.signal,
    );
    controller.abort(reason);
    await expect(work).rejects.toBe(reason);
  });
});
