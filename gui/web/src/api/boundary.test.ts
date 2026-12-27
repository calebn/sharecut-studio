import { beforeEach, describe, expect, it, vi } from "vitest";
import { auditionBoundary, loadBoundaryContext } from "./boundary";
import { DOCUMENT_COMMAND_TIMEOUT_MS } from "./documentTransport";

describe("boundary API", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              target: { kind: "trim", clip_id: "c1", edge: "out" },
              token: "a".repeat(64),
              track_id: "host",
              geometry: [
                {
                  id: "c1",
                  source_start: 1,
                  source_end: 4,
                  timeline_start: 10,
                  source_id: null,
                },
              ],
              current: { source_sec: 4, timeline_sec: 13 },
              limits: {
                min: 1.05,
                max: 4,
                fine_step_sec: 0.001,
                regular_step_sec: 0.01,
              },
            }),
            { status: 200 },
          ),
      ),
    );
  });

  it.each(["Load failed", "Failed to fetch"])(
    "projects network failure %s as a retryable load error",
    async (message) => {
      vi.mocked(fetch).mockRejectedValueOnce(new TypeError(message));
      await expect(
        loadBoundaryContext(
          "/tmp/episode.json",
          { kind: "trim", clip_id: "c1", edge: "out" },
          [],
        ),
      ).rejects.toMatchObject({
        name: "ApiError",
        code: "network_error",
        status: null,
        message:
          "The boundary couldn't load. Check your connection and try again.",
      });
    },
  );

  it("projects a network failure while reading the response body", async () => {
    const response = new Response("", { status: 200 });
    vi.spyOn(response, "json").mockRejectedValueOnce(
      new TypeError("Load failed"),
    );
    vi.mocked(fetch).mockResolvedValueOnce(response);
    await expect(
      loadBoundaryContext(
        "/tmp/episode.json",
        { kind: "trim", clip_id: "c1", edge: "out" },
        [],
      ),
    ).rejects.toMatchObject({
      name: "ApiError",
      code: "network_error",
      status: null,
      message:
        "The boundary couldn't load. Check your connection and try again.",
    });
  });

  it.each([401, 403])(
    "preserves refusal metadata when a %s response body fails",
    async (status) => {
      const response = new Response("", {
        status,
        headers: { "X-Sharecut-Error-Code": "authentication_required" },
      });
      vi.spyOn(response, "text").mockRejectedValueOnce(
        new TypeError("Load failed"),
      );
      vi.mocked(fetch).mockResolvedValueOnce(response);
      await expect(
        loadBoundaryContext(
          "/tmp/episode.json",
          { kind: "trim", clip_id: "c1", edge: "out" },
          [],
        ),
      ).rejects.toMatchObject({
        name: "ApiError",
        code: "authentication_required",
        status,
        message: "Sign in or check your access, then try again.",
      });
    },
  );

  it("preserves typed authentication refusals", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Sign in again." }), {
        status: 401,
        headers: { "X-Sharecut-Error-Code": "authentication_required" },
      }),
    );
    await expect(
      loadBoundaryContext(
        "/tmp/episode.json",
        { kind: "trim", clip_id: "c1", edge: "out" },
        [],
      ),
    ).rejects.toMatchObject({
      name: "ApiError",
      code: "authentication_required",
      status: 401,
      message: "Sign in again.",
    });
  });

  it("sends expected visible geometry and parses the host context", async () => {
    const geometry = [
      {
        id: "c1",
        source_start: 1,
        source_end: 4,
        timeline_start: 10,
        source_id: null,
      },
    ];
    const context = await loadBoundaryContext(
      "/tmp/episode.json",
      { kind: "trim", clip_id: "c1", edge: "out" },
      geometry,
    );
    expect(context.current).toEqual({ source_sec: 4, timeline_sec: 13 });
    expect(context.limits).toEqual({
      min: 1.05,
      max: 4,
      fine_step_sec: 0.001,
      regular_step_sec: 0.01,
    });
    const [, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    const body = init?.body;
    if (typeof body !== "string") throw new Error("request body missing");
    expect(JSON.parse(body)).toEqual({
      path: "/tmp/episode.json",
      target: { kind: "trim", clip_id: "c1", edge: "out" },
      expected_geometry: geometry,
    });
  });

  it("uses the edit share endpoint without leaking a host path", async () => {
    const geometry = [
      {
        id: "c1",
        source_start: 1,
        source_end: 4,
        timeline_start: 10,
        source_id: null,
      },
    ];
    await loadBoundaryContext(
      "share:guest-token",
      { kind: "trim", clip_id: "c1", edge: "out" },
      geometry,
    );
    const [url, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect(url).toBe("/api/review/guest-token/daw/boundary/context");
    const body = init?.body;
    if (typeof body !== "string") throw new Error("request body missing");
    expect(JSON.parse(body)).toEqual({
      target: { kind: "trim", clip_id: "c1", edge: "out" },
      expected_geometry: geometry,
    });
  });

  it("adds the preview token and host session token as separate query parameters", async () => {
    window.history.replaceState({}, "", "/?session_token=host-auth");
    vi.resetModules();
    const { boundaryAudioUrl } = await import("./boundary");
    const url = new URL(
      boundaryAudioUrl("/api/boundary/audio/opaque", "preview-state"),
      window.location.origin,
    );
    expect(url.pathname).toBe("/api/boundary/audio/opaque");
    expect(url.searchParams.get("expected_token")).toBe("preview-state");
    expect(url.searchParams.get("token")).toBe("host-auth");
  });
  describe("when the server never answers", () => {
    const target = { kind: "trim", clip_id: "c1", edge: "out" } as const;
    const hang = () =>
      vi.stubGlobal(
        "fetch",
        vi.fn(
          (_url: string, init?: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init?.signal?.addEventListener("abort", () =>
                reject(init.signal?.reason),
              );
            }),
        ),
      );

    it("gives up after the document command timeout with a plain message", async () => {
      vi.useFakeTimers();
      hang();
      const pending = loadBoundaryContext("/tmp/episode.json", target, []);
      const failure = expect(pending).rejects.toThrow(
        "The server didn't answer. Nothing was saved.",
      );
      await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS - 1);
      expect(vi.getTimerCount()).toBe(1);
      await vi.advanceTimersByTimeAsync(1);
      await failure;
      expect(vi.getTimerCount()).toBe(0);
      vi.useRealTimers();
    });

    it("gives up after the timeout when the caller's signal never aborts", async () => {
      vi.useFakeTimers();
      hang();
      const caller = new AbortController();
      const pending = loadBoundaryContext(
        "/tmp/episode.json",
        target,
        [],
        caller.signal,
      );
      const failure = expect(pending).rejects.toThrow(
        "The server didn't answer. Nothing was saved.",
      );
      await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS - 1);
      expect(vi.getTimerCount()).toBe(1);
      await vi.advanceTimersByTimeAsync(1);
      await failure;
      expect(caller.signal.aborted).toBe(false);
      expect(vi.getTimerCount()).toBe(0);
      vi.useRealTimers();
    });

    it("says what the caller asked when nothing is being saved", async () => {
      vi.useFakeTimers();
      hang();
      const pending = loadBoundaryContext(
        "/tmp/episode.json",
        target,
        [],
        new AbortController().signal,
        "The server didn't answer. Try again.",
      );
      const failure = expect(pending).rejects.toThrow(
        "The server didn't answer. Try again.",
      );
      await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS);
      await failure;
      vi.useRealTimers();
    });

    it("still stops at once when the caller aborts", async () => {
      vi.useFakeTimers();
      hang();
      const caller = new AbortController();
      const pending = loadBoundaryContext(
        "/tmp/episode.json",
        target,
        [],
        caller.signal,
      );
      const failure = expect(pending).rejects.toMatchObject({
        name: "AbortError",
      });
      caller.abort(new DOMException("Cancelled", "AbortError"));
      await failure;
      vi.useRealTimers();
    });
  });

  describe("auditionBoundary", () => {
    const roll = {
      kind: "roll",
      left_clip_id: "c1",
      right_clip_id: "c2",
    } as const;
    const windowOf = (side: string) => ({
      url: `/api/boundary/audition/opaque/${side}?expected_token=tok`,
      window_start_sec: 8.5,
      window_end_sec: 11.5,
      duration_sec: 3,
      seam_offset_sec: 1.5,
    });
    const answer = () =>
      new Response(
        JSON.stringify({
          token: "tok",
          actual_edit: { ...roll, delta_sec: -0.0123 },
          current: windowOf("current"),
          proposed: windowOf("proposed"),
        }),
        { status: 200 },
      );

    it("asks for the padding the caller names and defaults to 0.8 s", async () => {
      vi.mocked(fetch).mockImplementation(async () => answer());
      const edit = { ...roll, delta_sec: -0.0123 };
      await auditionBoundary("/tmp/episode.json", roll, edit, "tok");
      await auditionBoundary(
        "/tmp/episode.json",
        roll,
        edit,
        "tok",
        undefined,
        1.5,
      );
      const pads = vi
        .mocked(fetch)
        .mock.calls.map(
          ([, init]) =>
            (JSON.parse(init?.body as string) as { pad_sec: number }).pad_sec,
        );
      expect(pads).toEqual([0.8, 1.5]);
    });

    it("gives up after the document command timeout with a plain message", async () => {
      vi.useFakeTimers();
      vi.stubGlobal(
        "fetch",
        vi.fn(
          (_url: string, init?: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init?.signal?.addEventListener("abort", () =>
                reject(init.signal?.reason),
              );
            }),
        ),
      );
      const pending = auditionBoundary(
        "/tmp/episode.json",
        roll,
        { ...roll, delta_sec: 0.01 },
        "tok",
      );
      const failure = expect(pending).rejects.toThrow(
        "The server didn't answer. Try again.",
      );
      await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS);
      await failure;
      expect(vi.getTimerCount()).toBe(0);
      vi.useRealTimers();
    });
  });
});
