import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DOCUMENT_COMMAND_TIMEOUT_MS,
  LONG_DOCUMENT_COMMAND_TIMEOUT_MS,
  postGuestDocumentCommand,
  postHostDocumentCommand,
} from "./documentTransport";

describe("postHostDocumentCommand", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("aborts a POST that does not answer in time", async () => {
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
    const pending = postHostDocumentCommand("/tmp/episode.sharecut", {});
    const assertion = expect(pending).rejects.toMatchObject({
      name: "TimeoutError",
    });
    await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS);
    await assertion;
  });

  it("clears its timer once the server answers", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 200 })),
    );
    await postHostDocumentCommand("/tmp/episode.sharecut", {});
    expect(vi.getTimerCount()).toBe(0);
  });

  it("aborts a guest POST that does not answer in time", async () => {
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
    const pending = postGuestDocumentCommand("tok", {});
    const assertion = expect(pending).rejects.toMatchObject({
      name: "TimeoutError",
    });
    await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS);
    await assertion;
  });

  it("aborts when headers arrive but the body stalls", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async (_url: string, init?: RequestInit) =>
          new Response(
            new ReadableStream({
              start(controller) {
                init?.signal?.addEventListener("abort", () =>
                  controller.error(init.signal?.reason),
                );
              },
            }),
            { status: 200 },
          ),
      ),
    );
    const pending = postHostDocumentCommand("/tmp/episode.sharecut", {});
    const assertion = expect(pending).rejects.toMatchObject({
      name: "TimeoutError",
    });
    await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS);
    await assertion;
  });

  it("returns a refused command's typed failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "Refine required" }), {
            status: 409,
            headers: { "X-Sharecut-Error-Code": "transcript_refine_required" },
          }),
      ),
    );
    await expect(
      postHostDocumentCommand("/tmp/episode.sharecut", {}),
    ).resolves.toMatchObject({
      ok: false,
      status: 409,
      failure: {
        code: "transcript_refine_required",
        message: "Refine required",
      },
    });
  });

  it("returns the parsed body of an accepted command", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ ok: true, server_seq: 3 }), {
            status: 200,
          }),
      ),
    );
    await expect(
      postHostDocumentCommand("/tmp/episode.sharecut", {}),
    ).resolves.toEqual({ ok: true, data: { ok: true, server_seq: 3 } });
  });

  it("forwards expected_file in the JSON body and preserves 409 client_outdated", async () => {
    const fetchSpy = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(
          JSON.stringify({
            detail: {
              detail: "Project changed on disk",
              conflict: true,
              code: "client_outdated",
            },
          }),
          {
            status: 409,
            headers: { "X-Sharecut-Error-Code": "client_outdated" },
          },
        ),
    );
    vi.stubGlobal("fetch", fetchSpy);
    const body = {
      type: "SetTrackMute",
      expected_file: { mtime_ns: 1234, size: 567 },
    };
    const reply = await postHostDocumentCommand("/tmp/episode.sharecut", body);
    expect(reply).toMatchObject({
      ok: false,
      status: 409,
      failure: {
        code: "client_outdated",
        status: 409,
        message: "Project changed on disk",
      },
    });
    const init = fetchSpy.mock.calls[0]?.[1];
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual(body);
  });
});

describe("long document commands", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it.each(["ApproveEdits", "ImportMediaBatch"])(
    "lets %s run past the ordinary minute before giving up",
    async (type) => {
      vi.useFakeTimers();
      const aborted = vi.fn();
      vi.stubGlobal(
        "fetch",
        vi.fn(
          (_url: string, init?: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init?.signal?.addEventListener("abort", () => {
                aborted();
                reject(init.signal?.reason);
              });
            }),
        ),
      );
      const pending = postHostDocumentCommand("/tmp/episode.sharecut", {
        type,
      });
      const assertion = expect(pending).rejects.toMatchObject({
        name: "TimeoutError",
      });
      await vi.advanceTimersByTimeAsync(DOCUMENT_COMMAND_TIMEOUT_MS * 2);
      expect(aborted).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(LONG_DOCUMENT_COMMAND_TIMEOUT_MS);
      await assertion;
      expect(aborted).toHaveBeenCalledTimes(1);
    },
  );
});
