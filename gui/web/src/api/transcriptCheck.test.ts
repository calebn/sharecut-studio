import { afterEach, describe, expect, it, vi } from "vitest";
import { waiveTranscriptRefine } from "./documentTranscriptEdits";
import { recordProjectKey } from "./http";
import {
  loadTranscriptCheck,
  markTranscriptChecked,
  reopenTranscriptCheck,
} from "./transcriptCheck";

const status = {
  status: "done",
  clear: true,
  stale: false,
  mode: "waive_unattended",
  fingerprint: "fp",
  source: "user",
  notes: "",
  updated_at: "2026-10-27T10:00:00+00:00",
  hint: null,
  low_confidence_words: 3,
  low_confidence_threshold: 0.7,
};

function requestUrl(input: RequestInfo | URL | undefined): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  if (input instanceof Request) return input.url;
  throw new Error("fetch was called without a URL");
}

describe("transcript check client", () => {
  afterEach(() => vi.restoreAllMocks());

  it("reads the gate status for the project path", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify(status)));
    await expect(loadTranscriptCheck("/tmp/p.json")).resolves.toEqual(status);
    const [url] = fetch.mock.calls[0] ?? [];
    expect(requestUrl(url)).toContain(
      "/api/transcript/refine/status?path=%2Ftmp%2Fp.json",
    );
  });

  it("posts the path and optional notes to mark the transcript checked", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify(status)));
    await expect(markTranscriptChecked("/tmp/p.json")).resolves.toEqual(status);
    const [url, init] = fetch.mock.calls[0] ?? [];
    expect(requestUrl(url)).toContain("/api/transcript/refine/done");
    expect(init?.method).toBe("POST");
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual({ path: "/tmp/p.json" });
  });

  it("sends the expected fingerprint when given", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify(status)));
    await markTranscriptChecked("/tmp/p.json", undefined, "fp1");
    expect(JSON.parse(fetch.mock.calls[0]?.[1]?.body as string)).toEqual({
      path: "/tmp/p.json",
      expected_fingerprint: "fp1",
    });
  });

  it("surfaces a refusal from the server", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Not allowed" }), { status: 403 }),
    );
    await expect(markTranscriptChecked("/tmp/p.json")).rejects.toThrow(
      "Not allowed",
    );
  });

  it.each([
    ["a share guest", "share:guest"],
    ["a recording guest", recordProjectKey("guest")],
  ])("refuses %s without sending a request", async (_name, key) => {
    const fetch = vi.spyOn(globalThis, "fetch");
    await expect(loadTranscriptCheck(key)).rejects.toThrow(
      "only available to the host",
    );
    await expect(markTranscriptChecked(key)).rejects.toThrow(
      "only available to the host",
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("posts the path and the status and timestamp it expects to reopen the check", async () => {
    const pending = { ...status, status: "pending", clear: false };
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify(pending)));
    await expect(
      reopenTranscriptCheck("/tmp/p.json", {
        status: "waived",
        updated_at: "2026-10-27T10:00:00+00:00",
      }),
    ).resolves.toEqual(pending);
    const [url, init] = fetch.mock.calls[0] ?? [];
    expect(requestUrl(url)).toContain("/api/transcript/refine/reopen");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      path: "/tmp/p.json",
      expected_status: "waived",
      expected_updated_at: "2026-10-27T10:00:00+00:00",
    });
  });

  it("surfaces the moved-gate refusal with its code", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "moved" }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "transcript_gate_moved" },
      }),
    );
    await expect(
      reopenTranscriptCheck("/tmp/p.json", {
        status: "done",
        updated_at: "t",
      }),
    ).rejects.toMatchObject({ code: "transcript_gate_moved", status: 409 });
  });

  it("refuses a guest key without sending a reopen request", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    await expect(
      reopenTranscriptCheck("share:guest", { status: "done", updated_at: "t" }),
    ).rejects.toThrow("only available to the host");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("returns the waiver's updated_at", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ ...status, status: "waived" })),
    );
    await expect(
      waiveTranscriptRefine("/tmp/p.json", "Cut anyway"),
    ).resolves.toMatchObject({ updated_at: status.updated_at });
  });
});
