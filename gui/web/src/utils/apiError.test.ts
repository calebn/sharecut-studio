import { describe, expect, it } from "vitest";
import { pipelineJobSnapshot } from "../test/fixtures";
import {
  ApiError,
  CHAPTER_TIME_TAKEN_CODE,
  CHAPTER_TITLE_REQUIRED_CODE,
  errorMessage,
  INVALID_CHAPTER_CODE,
  isAbortError,
  isChapterRefusal,
  isClientOutdated,
  isModelNeeded,
  isPermanentRejection,
  isRetryLater,
  isServerTimeoutError,
  jobErrorText,
  modelNeededFromPayload,
  modelNeededOfJob,
  projectUnavailableReason,
  readApiError,
  readApiFailure,
  refusalReason,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "./apiError";

describe("errorMessage", () => {
  it("uses an Error's message even when a fallback is supplied", () => {
    expect(errorMessage(new Error("disk full"))).toBe("disk full");
    expect(errorMessage(new Error("disk full"), "save failed")).toBe(
      "disk full",
    );
  });

  it("uses a caller fallback for non-Errors and keeps one-argument stringification", () => {
    expect(errorMessage("plain", "save failed")).toBe("save failed");
    expect(errorMessage(null, "save failed")).toBe("save failed");
    expect(errorMessage("plain")).toBe("plain");
    expect(errorMessage(42)).toBe("42");
  });

  it("scrubs internal errors, paths, and raw Request failed statuses via plainError", () => {
    expect(errorMessage(new Error("internal error"))).not.toMatch(
      /internal error/i,
    );
    expect(
      errorMessage(new ApiError("Request failed (502)", null, 502)),
    ).not.toMatch(/Request failed/i);
    expect(
      errorMessage(new Error("Open failed: /Users/host/ep1/project.json")),
    ).toBe(
      "Open failed. Try again, or report a problem from Commands and shortcuts.",
    );
    const guestMsg = errorMessage(
      new Error("Open failed: /Users/host/ep1/project.json"),
      undefined,
      { guest: true },
    );
    expect(guestMsg).toBe("Open failed. Try again in a moment.");
    expect(guestMsg).not.toMatch(/report a problem/i);
  });
});

describe("readApiFailure for a dead review link", () => {
  const answered = (url: string, detail: string, code: string | null) => {
    const response = new Response(JSON.stringify({ detail }), {
      status: 404,
      headers: code ? { "X-Sharecut-Error-Code": code } : {},
    });
    Object.defineProperty(response, "url", { value: url });
    return response;
  };
  const SENTENCE = "That didn't go through. Try again in a moment.";

  it.each([
    "invalid or revoked share token",
    "This share was revoked. Ask the host for a new link.",
  ])(
    "never repeats the server's wording (%s) on a guest route",
    async (detail) => {
      const error = await readApiFailure(
        answered(
          "http://host/api/review/tok/comments",
          detail,
          "share_not_found",
        ),
      );
      expect(error.message).toBe(SENTENCE);
      expect(error.code).toBe("share_not_found");
      expect(error.status).toBe(404);
    },
  );

  it("keeps the server's text for the host's own share routes", async () => {
    const error = await readApiFailure(
      answered(
        "http://host/api/shares/tok/revoke",
        "invalid or revoked share token",
        "share_not_found",
      ),
    );
    expect(error.message).toBe("invalid or revoked share token");
  });

  it("keeps the text of a 404 that carries another code or none", async () => {
    for (const code of ["comment_not_found", null]) {
      const error = await readApiFailure(
        answered(
          "http://host/api/review/tok/comments",
          "No such comment",
          code,
        ),
      );
      expect(error.message).toBe("No such comment");
    }
  });
});

describe("readApiFailure for missing guest audio", () => {
  const answered = (
    url: string,
    detail: string,
    code: string,
    status = 409,
  ) => {
    const response = new Response(JSON.stringify({ detail }), {
      status,
      headers: { "X-Sharecut-Error-Code": code },
    });
    Object.defineProperty(response, "url", { value: url });
    return response;
  };
  const GUEST_AUDIO_MESSAGE =
    "Shared audio unavailable. Ask the host to check the link.";

  it.each([
    [
      "segment_source_missing",
      "Track t1 clip c1 missing source s1. Run assemble_timeline first.",
    ],
    ["stem_missing", "Missing stem for track t1. Run assemble_timeline first."],
  ])(
    "rewrites %s on a guest review route without leaking host internals",
    async (code, detail) => {
      const error = await readApiFailure(
        answered("http://host/api/review/tok/audio/proxy", detail, code),
      );
      expect(error.message).toBe(GUEST_AUDIO_MESSAGE);
      expect(error.code).toBe(code);
    },
  );

  it.each([
    [
      "segment_source_missing",
      "Track t1 clip c1 missing source s1. Run assemble_timeline first.",
    ],
    ["stem_missing", "Missing stem for track t1. Run assemble_timeline first."],
  ])("keeps %s detail on host routes", async (code, detail) => {
    const error = await readApiFailure(
      answered("http://host/api/audio/proxy", detail, code),
    );
    expect(error.message).toBe(detail);
  });
});

describe("readApiFailure", () => {
  it("retains the stable code and human-readable message", async () => {
    const response = new Response(
      JSON.stringify({ detail: "Transcript refine is required before edits." }),
      {
        status: 409,
        headers: {
          "Content-Type": "application/json",
          "X-Sharecut-Error-Code": TRANSCRIPT_REFINE_REQUIRED_CODE,
        },
      },
    );

    const error = await readApiFailure(response);
    expect(error.message).toBe("Transcript refine is required before edits.");
    expect(error.code).toBe(TRANSCRIPT_REFINE_REQUIRED_CODE);
  });

  it("unwraps nested FastAPI conflict details", async () => {
    const response = new Response(
      JSON.stringify({
        detail: {
          detail: "Envelope changed; refresh and retry.",
          conflict: true,
        },
      }),
      { status: 409 },
    );
    const error = await readApiFailure(response);
    expect(error.message).toBe("Envelope changed; refresh and retry.");
  });

  it("keeps the HTTP status for callers that branch on it", async () => {
    const error = await readApiFailure(new Response("stale", { status: 409 }));
    expect(error.status).toBe(409);
    expect(isPermanentRejection(error)).toBe(true);
  });

  it.each([
    ["30", 30],
    [" 7 ", 7],
    ["0", 0],
    ["Wed, 21 Oct 2026 07:28:00 GMT", null],
    ["-5", null],
    ["1.5", null],
  ])("reads a Retry-After of %j as %j seconds", async (header, seconds) => {
    const error = await readApiFailure(
      new Response("slow down", {
        status: 429,
        headers: { "Retry-After": header },
      }),
    );
    expect(error.retryAfterSec).toBe(seconds);
  });

  it("has no retryAfterSec without the header", async () => {
    const error = await readApiFailure(new Response("x", { status: 500 }));
    expect(error.retryAfterSec).toBeNull();
  });

  it("maps a bare JSON string host-offline body to plain guest-actionable copy", async () => {
    const error = await readApiFailure(
      new Response(JSON.stringify("Host offline"), { status: 502 }),
    );
    expect(error.message).toBe(
      "This link isn't reachable right now. Ask the host to open ShareCut and try again.",
    );
    expect(error.message).not.toMatch(/host offline|podcast tunnel/i);
  });

  it("maps a nested host-offline detail to plain guest-actionable copy", async () => {
    const error = await readApiFailure(
      new Response(JSON.stringify({ detail: { detail: "Host offline" } }), {
        status: 502,
      }),
    );
    expect(error.message).not.toMatch(/host offline|podcast tunnel/i);
    expect(error.message).toMatch(/ask the host/i);
  });

  it("maps empty bodies to status-family guidance instead of raw Request failed (status)", async () => {
    for (const [status, pattern] of [
      [401, /Sign in or check your access/i],
      [404, /isn't available right now/i],
      [408, /took too long/i],
      [409, /changed while you were working/i],
      [413, /too large/i],
      [429, /Too many requests/i],
      [502, /couldn't complete that right now/i],
      [400, /couldn't be completed/i],
    ] as const) {
      const error = await readApiFailure(new Response("", { status }));
      expect(error.message).toMatch(pattern);
      expect(error.message).not.toMatch(/Request failed|\(\d{3}\)/i);
    }
  });

  it("stops unwrapping past the supported nesting depth", async () => {
    const deep = { detail: { detail: { detail: { detail: "too deep" } } } };
    const text = JSON.stringify(deep);
    const error = await readApiFailure(new Response(text, { status: 400 }));
    expect(error.message).toBe(text);
  });
});

const HOST_MODEL = {
  id: "whisper",
  model: "small.en",
  label: "Whisper small.en",
  purpose: "Transcribes speech",
  size: "466 MB",
  size_bytes: 488_000_000,
  command: "podcast bootstrap --model whisper",
  state: "missing",
};

function modelNeeded(body: unknown, status = 409, code = "model_needed") {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "X-Sharecut-Error-Code": code },
  });
}

describe("readApiFailure model_needed", () => {
  it("keeps the nested host model without its command", async () => {
    const error = await readApiFailure(
      modelNeeded({ detail: { detail: "Needs Whisper.", model: HOST_MODEL } }),
    );
    expect(error.message).toBe("Needs Whisper.");
    expect(error.model).toEqual({
      id: "whisper",
      variant: "small.en",
      label: "Whisper small.en",
      purpose: "Transcribes speech",
      size: "466 MB",
      sizeBytes: 488_000_000,
      state: "missing",
    });
    expect(error.model).not.toHaveProperty("command");
    expect(isModelNeeded(error)).toBe(true);
  });

  it("reads a top-level model", async () => {
    const error = await readApiFailure(
      modelNeeded({ detail: "Needs Whisper.", model: HOST_MODEL }),
    );
    expect(error.model?.id).toBe("whisper");
  });

  it("has no model for a guest body", async () => {
    const error = await readApiFailure(
      modelNeeded({ detail: "Ask the host to open ShareCut Studio." }),
    );
    expect(error.model).toBeNull();
    expect(isModelNeeded(error)).toBe(false);
  });

  it("ignores other statuses and codes", async () => {
    const body = { detail: { detail: "x", model: HOST_MODEL } };
    expect((await readApiFailure(modelNeeded(body, 500))).model).toBeNull();
    expect(
      (await readApiFailure(modelNeeded(body, 409, "other"))).model,
    ).toBeNull();
  });

  it("returns no model for malformed bodies", async () => {
    const bad = { ...HOST_MODEL, label: undefined };
    const nan = { ...HOST_MODEL, size_bytes: "big" };
    expect(
      (await readApiFailure(modelNeeded({ detail: { model: bad } }))).model,
    ).toBeNull();
    expect(
      (await readApiFailure(modelNeeded({ detail: { model: nan } }))).model
        ?.sizeBytes,
    ).toBeNull();
    const notJson = new Response("<html>", {
      status: 409,
      headers: { "X-Sharecut-Error-Code": "model_needed" },
    });
    expect((await readApiFailure(notJson)).model).toBeNull();
  });

  it("leaves readApiError output unchanged", async () => {
    expect(
      await readApiError(
        modelNeeded({
          detail: { detail: "Needs Whisper.", model: HOST_MODEL },
        }),
      ),
    ).toBe("Needs Whisper.");
  });
});

describe("isPermanentRejection", () => {
  it("is true only for a 4xx other than 408 / 429", () => {
    for (const status of [400, 403, 404, 409, 422]) {
      expect(isPermanentRejection(new ApiError("x", null, status))).toBe(true);
    }
    for (const status of [408, 429, 500, 503]) {
      expect(isPermanentRejection(new ApiError("x", null, status))).toBe(false);
    }
    expect(isPermanentRejection(new ApiError("x", null, null))).toBe(false);
    expect(isPermanentRejection(new Error("offline"))).toBe(false);
  });
});

it("keeps document replay pending when the pinned published version is unavailable", () => {
  const unavailable = new ApiError("x", "frozen_review_view_unavailable", 409);
  expect(isRetryLater(unavailable)).toBe(true);
  expect(isPermanentRejection(unavailable)).toBe(false);
  expect(isRetryLater(new ApiError("x", "document_conflict", 409))).toBe(false);
});

it("treats 409 client_outdated as recoverable rather than permanent rejection", () => {
  const outdated = new ApiError("Changed on disk", "client_outdated", 409);
  expect(isClientOutdated(outdated)).toBe(true);
  expect(isPermanentRejection(outdated)).toBe(false);
  expect(isClientOutdated(new ApiError("x", "document_conflict", 409))).toBe(
    false,
  );
  expect(isClientOutdated(new ApiError("x", "client_outdated", 400))).toBe(
    false,
  );
});

describe("isServerTimeoutError", () => {
  it("recognizes document load timeouts", () => {
    expect(
      isServerTimeoutError(
        new DOMException("The server didn't answer.", "TimeoutError"),
      ),
    ).toBe(true);
    expect(isServerTimeoutError(new Error("The server didn't answer."))).toBe(
      true,
    );
    expect(isServerTimeoutError(new Error("network down"))).toBe(false);
  });
});

describe("isAbortError", () => {
  it("accepts a DOMException or Error named AbortError", () => {
    expect(isAbortError(new DOMException("Aborted", "AbortError"))).toBe(true);
    const err = new Error("stop");
    err.name = "AbortError";
    expect(isAbortError(err)).toBe(true);
  });

  it("rejects other errors and non-errors", () => {
    expect(isAbortError(new DOMException("x", "NotFoundError"))).toBe(false);
    expect(isAbortError(new Error("boom"))).toBe(false);
    expect(isAbortError("AbortError")).toBe(false);
    expect(isAbortError(null)).toBe(false);
  });
});

describe("refusalReason", () => {
  it("is what errorMessage gives for the gate's refusal, so toasts carry no commands", () => {
    const gate = new ApiError(
      "Run `podcast transcript refine-waive --reason ...`",
      TRANSCRIPT_REFINE_REQUIRED_CODE,
      409,
    );
    expect(errorMessage(gate)).toBe(refusalReason(gate));
    expect(errorMessage(gate)).not.toMatch(/podcast/);
  });

  it("explains how to recover a stale insert from Needs attention", () => {
    expect(
      refusalReason(
        new ApiError(
          "Dry run tl-old no longer matches tl-new.",
          "segment_timeline_changed",
          400,
        ),
      ),
    ).toBe(
      "The timeline changed before the segment could be inserted. Open Insert segment and check a fresh preview.",
    );
  });

  it("keeps a refusal's own message", () => {
    expect(
      refusalReason(new ApiError("Clip is gone", "document_conflict", 409)),
    ).toBe("Clip is gone");
  });

  it("replaces the transcript-refine gate's command-line advice with the app's one action", () => {
    const reason = refusalReason(
      new ApiError(
        "Run `podcast transcript refine-waive --reason ...`",
        TRANSCRIPT_REFINE_REQUIRED_CODE,
        409,
      ),
    );
    expect(reason).toMatch(/waive it with a reason/);
    expect(reason).not.toMatch(/podcast|--reason/);
  });
});

describe("projectUnavailableReason", () => {
  const damaged = new ApiError("raw", "project_unreadable", 500);

  it("tells the host how to recover and a guest to ask the owner", () => {
    expect(projectUnavailableReason(damaged, false)).toContain("backup");
    const guest = projectUnavailableReason(damaged, true);
    expect(guest).toContain("Ask the project owner");
    expect(guest).not.toContain("backup");
  });

  it("is null for any other failure", () => {
    expect(
      projectUnavailableReason(new ApiError("x", "bad", 400), false),
    ).toBeNull();
  });
});

describe("modelNeededFromPayload", () => {
  it("reads the model fields of a failed job snapshot", () => {
    expect(
      modelNeededFromPayload({
        id: "whisper",
        model: "small",
        label: "Whisper small",
        size: "~480 MB",
        size_bytes: 480_000_000,
        state: "missing",
      }),
    ).toMatchObject({
      id: "whisper",
      variant: "small",
      sizeBytes: 480_000_000,
    });
  });

  it("rejects a payload without the fields a prompt needs", () => {
    expect(modelNeededFromPayload(null)).toBeNull();
    expect(modelNeededFromPayload({ id: "whisper" })).toBeNull();
  });
});

describe("jobErrorText", () => {
  const RNNOISE = {
    id: "rnnoise",
    model: "rnnoise",
    label: "Noise reduction (RNNoise)",
    purpose: "noise reduction",
    size: "~0.3 MB",
    size_bytes: 297_646,
    state: "missing",
  };
  const raw =
    "needs Noise reduction (RNNoise); run `podcast bootstrap --component rnnoise`";

  it("reads a missing model plainly and keeps the command out", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      error: raw,
      error_code: "model_needed",
      error_model: RNNOISE,
    });
    expect(jobErrorText(job)).toBe(
      "Noise reduction (RNNoise) is not downloaded.",
    );
    expect(modelNeededOfJob(job)?.id).toBe("rnnoise");
  });

  it("reads a refused transcript gate as one plain sentence without the command text", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      error:
        "Transcript refine is required. Run podcast-transcript-refine, then `podcast transcript refine-done`.",
      error_code: TRANSCRIPT_REFINE_REQUIRED_CODE,
    });
    expect(jobErrorText(job)).toBe(
      "The transcript isn't checked yet. Check it, then try again.",
    );
  });

  it("reads the gate sentence even when the job carries no error text", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      error: null,
      error_code: TRANSCRIPT_REFINE_REQUIRED_CODE,
    });
    expect(jobErrorText(job)).toBe(
      "The transcript isn't checked yet. Check it, then try again.",
    );
  });

  it("passes every other error through", () => {
    const job = pipelineJobSnapshot({ status: "error", error: "boom" });
    expect(jobErrorText(job)).toBe("boom");
    expect(modelNeededOfJob(job)).toBeNull();
  });
});

describe("isChapterRefusal", () => {
  it("pins the three chapter codes", () => {
    expect([
      CHAPTER_TITLE_REQUIRED_CODE,
      CHAPTER_TIME_TAKEN_CODE,
      INVALID_CHAPTER_CODE,
    ]).toEqual([
      "chapter_title_required",
      "chapter_time_taken",
      "invalid_chapter",
    ]);
  });

  it.each([
    [
      new ApiError("A chapter needs a title", "chapter_title_required", 400),
      true,
    ],
    [
      new ApiError("Intro already starts at 0:12", "chapter_time_taken", 400),
      true,
    ],
    [
      new ApiError(
        "chapter time must be at most 1e12 seconds",
        "invalid_chapter",
        400,
      ),
      true,
    ],
    [new ApiError("No chapter is titled X", "chapter_not_found", 404), false],
    [new ApiError("boom", null, 400), false],
    [Object.assign(new Error("x"), { code: "chapter_time_taken" }), false],
    [{ code: "chapter_time_taken", message: "x" }, false],
    [null, false],
  ])("%#: %s is %s", (err, expected) => {
    expect(isChapterRefusal(err)).toBe(expected);
  });
});
