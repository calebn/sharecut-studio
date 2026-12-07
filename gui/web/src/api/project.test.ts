import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../utils/apiError";
import {
  downloadProjectFile,
  loadDocumentState,
  UnusableAnswerError,
} from "./project";

vi.mock("../sessionAuth", () => ({
  authHeaders: (extra?: HeadersInit) => new Headers(extra),
}));

const DIGEST = "a".repeat(64);

function answer(body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body))),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("loadDocumentState", () => {
  it("returns an answer that has a sequence and a basis", async () => {
    answer({ server_seq: 3, state_token: DIGEST });
    await expect(loadDocumentState("/tmp/ep.sharecut")).resolves.toMatchObject({
      server_seq: 3,
    });
  });

  it.each([
    ["a body that is not a document", null],
    ["a body with no sequence", { state_token: DIGEST }],
    ["a negative sequence", { server_seq: -1, state_token: DIGEST }],
    ["a body with no basis", { server_seq: 1 }],
    ["a basis that is not a digest", { server_seq: 1, state_token: "x" }],
  ])("throws an UnusableAnswerError for %s", async (_name, body) => {
    answer(body);
    await expect(loadDocumentState("/tmp/ep.sharecut")).rejects.toBeInstanceOf(
      UnusableAnswerError,
    );
  });
});

describe("downloadProjectFile", () => {
  it("fetches the file whole and names it from the server's file name", async () => {
    const fetched = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response('{"version":"2.10"}', {
          headers: {
            "content-disposition":
              'attachment; filename="show-2026-03-09-1405.sharecut"',
          },
        }),
    );
    vi.stubGlobal("fetch", fetched);
    const { blob, filename } = await downloadProjectFile(
      "/tmp/ep/episode.sharecut",
    );
    expect(filename).toBe("show-2026-03-09-1405.sharecut");
    expect(await blob.text()).toBe('{"version":"2.10"}');
    expect(fetched.mock.calls[0]?.[0]).toBe(
      `/api/project/file?path=${encodeURIComponent("/tmp/ep/episode.sharecut")}`,
    );
  });

  it("passes the abort signal to fetch", async () => {
    const fetched = vi.fn(
      async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response("{}"),
    );
    vi.stubGlobal("fetch", fetched);
    const controller = new AbortController();
    await downloadProjectFile("/tmp/ep/episode.sharecut", controller.signal);
    const sent = fetched.mock.calls[0]?.[1]?.signal;
    expect(sent).toBeInstanceOf(AbortSignal);
    controller.abort();
    expect(sent?.aborted).toBe(true);
  });

  it("falls back to a .sharecut name when the server names no usable file", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response("{}", {
            headers: { "content-disposition": 'attachment; filename="a b"' },
          }),
      ),
    );
    expect(
      (await downloadProjectFile("/tmp/ep/episode.sharecut")).filename,
    ).toMatch(/\.sharecut$/);
  });

  it("throws the server's coded refusal", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "gone" }), {
            status: 404,
            headers: {
              "Content-Type": "application/json",
              "X-Sharecut-Error-Code": "project_not_found",
            },
          }),
      ),
    );
    const failure = await downloadProjectFile("/tmp/ep/episode.sharecut").catch(
      (error: unknown) => error,
    );
    expect(failure).toBeInstanceOf(ApiError);
    expect(failure).toMatchObject({ code: "project_not_found", status: 404 });
  });
});
