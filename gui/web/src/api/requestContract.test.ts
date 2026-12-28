import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cachedFetchArrayBuffer } from "../audio/chunkCache";
import { loadRecordBootstrap } from "../record/recordBootstrap";
import { guestRecordUploadTransport } from "../record/upload/http";
import {
  audioErrorLabel,
  PAUSED_WITHOUT_SOUND,
  RELEASED_AUDIO_ASK_HOST,
  RELEASED_AUDIO_FETCH_CANCELLED,
  RELEASED_AUDIO_PRESS_PLAY,
} from "../utils/audioErrorLabel";
import {
  addCommentReply,
  createComment,
  setCommentActionDone,
} from "./comments";
import { postGuestDocumentCommand } from "./documentTransport";
import {
  addGlossaryEntry,
  listGlossaryEntries,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "./glossary";
import { setRestoreHolder } from "./http";
import { cancelStagedMediaBatch } from "./mediaImport";
import { loadProxyManifest, loadSessionMeta } from "./mediaSession";
import {
  loadPipelineSteps,
  loadTranscriptLanguageStatus,
  startRenderPreview,
} from "./pipeline";
import {
  createEpisodeProject,
  loadDocumentState,
  loadProjectMeta,
  loadReviewBootstrap,
  uploadMediaFile,
} from "./project";
import { loadWaveformSnap, loadWaveformStatus } from "./waveform";

function urlOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  return input instanceof URL ? input.href : input.url;
}

vi.mock("../sessionAuth", () => ({
  getSessionToken: () => "host-secret",
  authHeaders: (extra?: HeadersInit) => {
    const out: Record<string, string> = {};
    new Headers(extra).forEach((v, k) => {
      out[k] = v;
    });
    out["X-Podcast-Token"] = "host-secret";
    return out;
  },
}));

type Seen = { url: string; method: string; token: string | null };

let seen: Seen[];

function respond(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

beforeEach(() => {
  seen = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      seen.push({
        url: urlOf(input),
        method: init?.method ?? "GET",
        token: new Headers(init?.headers).get("X-Podcast-Token"),
      });
      return respond({
        server_seq: 1,
        state_token: "a".repeat(64),
        complete: true,
        rel_path: "a.wav",
        stage_id: "deadbeef0001/aabbccdd0001",
        cancelled: true,
        batch_id: "deadbeef0001",
        mtime_ns: 1,
        size: 2,
        comment: { id: "c1" },
        comment_id: "c1",
        reply: { id: "r1" },
        job: { id: "j1", status: "ok", error: null },
        segments: [],
        steps: [],
        media: {},
      });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const HOST = "/tmp/ep one.project.json";
const GUEST = "share:tok/1";

describe("host requests carry the session token", () => {
  it("sends X-Podcast-Token on every host route", async () => {
    await loadPipelineSteps();
    await loadTranscriptLanguageStatus(HOST, "es");
    await loadProjectMeta(HOST);
    await loadProxyManifest(HOST);
    await loadProxyManifest(HOST, "original");
    await createEpisodeProject("/ws", "Ep");
    await loadDocumentState(HOST, "full");
    await uploadMediaFile(HOST, new File(["x"], "a.wav"));
    await loadWaveformStatus(HOST, "raw");
    await loadWaveformSnap(HOST, "t1", 1, 2);
    await suggestGlossaryEntry(HOST, "wazoo", "Wazzu");
    await addGlossaryEntry(HOST, "wazoo", "Wazzu");
    await removeGlossaryEntry(HOST, "g 1");
    await listGlossaryEntries(HOST);
    expect(seen).toEqual([
      { url: "/api/pipeline/steps", method: "GET", token: "host-secret" },
      {
        url: "/api/transcript/language-status?path=%2Ftmp%2Fep+one.project.json&language=es",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/project/meta?path=%2Ftmp%2Fep%20one.project.json",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/proxy/manifest?path=%2Ftmp%2Fep+one.project.json&mode=edited",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/proxy/manifest?path=%2Ftmp%2Fep+one.project.json&mode=original",
        method: "GET",
        token: "host-secret",
      },
      { url: "/api/project/create", method: "POST", token: "host-secret" },
      {
        url: "/api/document/state?path=%2Ftmp%2Fep%20one.project.json&phase=full",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/media/upload?filename=a.wav&chunk_index=0&total_chunks=1&path=%2Ftmp%2Fep+one.project.json",
        method: "POST",
        token: "host-secret",
      },
      {
        url: "/api/waveform/status?path=%2Ftmp%2Fep+one.project.json&kind=raw",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/waveform-snap?path=%2Ftmp%2Fep+one.project.json&track_id=t1&start=1&end=2&timeline=false",
        method: "GET",
        token: "host-secret",
      },
      {
        url: "/api/transcript/glossary/suggest",
        method: "POST",
        token: "host-secret",
      },
      { url: "/api/transcript/glossary", method: "POST", token: "host-secret" },
      {
        url: "/api/transcript/glossary/g%201?path=%2Ftmp%2Fep%20one.project.json",
        method: "DELETE",
        token: "host-secret",
      },
      {
        url: "/api/transcript/glossary?path=%2Ftmp%2Fep%20one.project.json",
        method: "GET",
        token: "host-secret",
      },
    ]);
  });
});

describe("share guest requests go to the review base without the host token", () => {
  it("routes every guest call under /api/review/<token>", async () => {
    await loadReviewBootstrap("tok/1");
    await loadProjectMeta(GUEST);
    await loadDocumentState(GUEST);
    await loadProxyManifest(GUEST);
    await createComment(GUEST, {
      body: "b",
      author: "a",
      timelineStart: 1,
    });
    await setCommentActionDone(GUEST, "c 1", "a 1", { done: true, by: "g" });
    await addCommentReply(GUEST, "c 1", {
      body: "r",
      author: "g",
      timesHeadId: null,
    });
    await uploadMediaFile(GUEST, new File(["x"], "a.wav"));
    await startRenderPreview(GUEST);
    await loadWaveformStatus(GUEST, "raw");
    await loadWaveformSnap(GUEST, "t1", 1, 2);
    await postGuestDocumentCommand("tok/1", { type: "Noop" });
    expect(seen).toEqual([
      { url: "/api/review/tok%2F1/project", method: "GET", token: null },
      { url: "/api/review/tok%2F1/daw/meta", method: "GET", token: null },
      {
        url: "/api/review/tok%2F1/daw/document/state?phase=shell",
        method: "GET",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/proxy/manifest",
        method: "GET",
        token: null,
      },
      { url: "/api/review/tok%2F1/comments", method: "POST", token: null },
      {
        url: "/api/review/tok%2F1/comments/c%201/actions/a%201/done",
        method: "POST",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/comments/c%201/replies",
        method: "POST",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/media/upload?filename=a.wav&chunk_index=0&total_chunks=1",
        method: "POST",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/render-preview",
        method: "POST",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/render-preview/j1",
        method: "GET",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/waveform/status",
        method: "GET",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/waveform-snap?track_id=t1&start=1&end=2&timeline=false",
        method: "GET",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/document/command",
        method: "POST",
        token: null,
      },
    ]);
  });
});

describe("record guest requests use the record base and lease headers", () => {
  it("sends participant and lease, never the host token", async () => {
    const headers: Array<[string | null, string | null]> = [];
    vi.mocked(fetch).mockImplementation(
      (input: RequestInfo | URL, init?: RequestInit) => {
        const h = new Headers(init?.headers);
        seen.push({
          url: urlOf(input),
          method: init?.method ?? "GET",
          token: h.get("X-Podcast-Token"),
        });
        headers.push([h.get("X-Record-Participant"), h.get("X-Record-Lease")]);
        return Promise.resolve(respond({ segments: [], acked: true }));
      },
    );
    await loadRecordBootstrap("tok/1");
    const upload = guestRecordUploadTransport("tok/1", "p1", "l1");
    await upload.status();
    await upload.revokeRoomTone?.();
    expect(seen).toEqual([
      { url: "/api/rec/tok%2F1/bootstrap", method: "GET", token: null },
      { url: "/api/rec/tok%2F1/upload", method: "GET", token: null },
      {
        url: "/api/rec/tok%2F1/upload?kind=room_tone",
        method: "DELETE",
        token: null,
      },
    ]);
    expect(headers).toEqual([
      [null, null],
      ["p1", "l1"],
      ["p1", "l1"],
    ]);
  });
});

describe("proxy chunks", () => {
  it("fetch the server-issued url as given", async () => {
    vi.stubGlobal("caches", undefined);
    vi.mocked(fetch).mockImplementation(
      (input: RequestInfo | URL, init?: RequestInit) => {
        seen.push({
          url: urlOf(input),
          method: init?.method ?? "GET",
          token: new Headers(init?.headers).get("X-Podcast-Token"),
        });
        return Promise.resolve(new Response(new Uint8Array([1, 2])));
      },
    );
    const buf = await cachedFetchArrayBuffer("share:tok", {
      kind: "track",
      artifactId: "t",
      hash: "h",
      index: 0,
      url: "/api/review/tok/daw/proxy/t/h/0",
    });
    expect(buf.byteLength).toBe(2);
    expect(seen).toEqual([
      { url: "/api/review/tok/daw/proxy/t/h/0", method: "GET", token: null },
    ]);
  });
});

describe("refusals keep the host message and code", () => {
  it.each([
    [
      "a guest comment",
      () => createComment(GUEST, { body: "b", author: "a", timelineStart: 1 }),
    ],
    ["host project meta", () => loadProjectMeta(HOST)],
    ["host proxy manifest", () => loadProxyManifest(HOST)],
    ["host session meta", () => loadSessionMeta(HOST)],
    ["host pipeline steps", () => loadPipelineSteps()],
  ])("%s", async (_name, call) => {
    vi.mocked(fetch).mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            detail: "This share is read-only. Ask the host for edit access.",
          }),
          {
            status: 403,
            headers: { "X-Sharecut-Error-Code": "share_read_only" },
          },
        ),
      ),
    );
    await expect(call()).rejects.toMatchObject({
      name: "ApiError",
      message: "This share is read-only. Ask the host for edit access.",
      code: "share_read_only",
      status: 403,
    });
  });

  it("routes staged uploads and batch cancellation on both host and guest", async () => {
    await uploadMediaFile(HOST, new File(["x"], "a.wav"), {
      stageOnly: true,
      batchId: "deadbeef0001",
    });
    await cancelStagedMediaBatch(HOST, "deadbeef0001");
    await uploadMediaFile(GUEST, new File(["x"], "a.wav"), {
      stageOnly: true,
      batchId: "deadbeef0001",
    });
    await cancelStagedMediaBatch(GUEST, "deadbeef0001");
    expect(seen).toEqual([
      {
        url: "/api/media/upload?filename=a.wav&chunk_index=0&total_chunks=1&stage_only=true&batch_id=deadbeef0001&path=%2Ftmp%2Fep+one.project.json",
        method: "POST",
        token: "host-secret",
      },
      {
        url: "/api/media/upload/deadbeef0001?path=%2Ftmp%2Fep%20one.project.json",
        method: "DELETE",
        token: "host-secret",
      },
      {
        url: "/api/review/tok%2F1/daw/media/upload?filename=a.wav&chunk_index=0&total_chunks=1&stage_only=true&batch_id=deadbeef0001",
        method: "POST",
        token: null,
      },
      {
        url: "/api/review/tok%2F1/daw/media/upload/deadbeef0001",
        method: "DELETE",
        token: null,
      },
    ]);
  });
});

describe("a guest's proxy manifest for freed originals", () => {
  const released = () =>
    vi.fn(async (input: RequestInfo | URL) => {
      seen.push({ url: urlOf(input), method: "GET", token: null });
      return new Response(
        JSON.stringify({ detail: "Ask the host to restore it." }),
        {
          status: 404,
          headers: { "X-Sharecut-Error-Code": "source_released" },
        },
      );
    });

  it("says Play fetches it back when nothing was asked yet", async () => {
    vi.stubGlobal("fetch", released());
    await expect(loadProxyManifest(GUEST)).rejects.toMatchObject({
      code: "source_released",
      message: RELEASED_AUDIO_PRESS_PLAY,
    });
    expect(seen.map((r) => r.url)).toEqual([
      "/api/review/tok%2F1/daw/proxy/manifest",
    ]);
  });

  it("resends a Play while the fetch runs with that press's own id", async () => {
    const answers = [
      new Response("{}", {
        status: 503,
        headers: {
          "X-Sharecut-Error-Code": "source_restoring",
          "Retry-After": "2",
        },
      }),
      respond({ tracks: {} }),
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        seen.push({ url: urlOf(input), method: "GET", token: null });
        return answers.shift() ?? respond({});
      }),
    );
    setRestoreHolder(() => ({ wait: async () => {}, end: () => {} }));
    try {
      await loadProxyManifest(GUEST, "edited", true, "press-0001");
    } finally {
      setRestoreHolder(null);
    }
    expect(seen.map((r) => r.url)).toEqual([
      "/api/review/tok%2F1/daw/proxy/manifest?restore=true&play=press-0001",
      "/api/review/tok%2F1/daw/proxy/manifest?restore=true&play=press-0001",
    ]);
  });

  it("says Play fetches it again when this link's own job cancelled the fetch", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        seen.push({ url: urlOf(input), method: "GET", token: null });
        return new Response(JSON.stringify({ detail: "cancelled here" }), {
          status: 404,
          headers: { "X-Sharecut-Error-Code": "source_cancelled" },
        });
      }),
    );
    await expect(
      loadProxyManifest(GUEST, "edited", true, "press-0001"),
    ).rejects.toMatchObject({
      code: "source_cancelled",
      message: RELEASED_AUDIO_FETCH_CANCELLED,
    });
  });

  it("asks for the fetch on Play and says to ask the host when it is refused", async () => {
    vi.stubGlobal("fetch", released());
    await expect(
      loadProxyManifest(GUEST, "edited", true),
    ).rejects.toMatchObject({
      code: "source_released",
      message: RELEASED_AUDIO_ASK_HOST,
    });
    expect(seen.map((r) => r.url)).toEqual([
      "/api/review/tok%2F1/daw/proxy/manifest?restore=true",
    ]);
  });
});

it("says why a link that was paused without its sound is silent", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response("{}", {
          status: 409,
          headers: {
            "X-Sharecut-Error-Code": "paused_review_view_unavailable",
          },
        }),
    ),
  );
  await expect(loadProxyManifest(GUEST)).rejects.toMatchObject({
    message: PAUSED_WITHOUT_SOUND,
  });
  expect(audioErrorLabel(PAUSED_WITHOUT_SOUND)).toBe("Paused without sound");
});

describe("the host's proxy manifest for freed originals", () => {
  const answer = () =>
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({ detail: "Run: podcast storage restore-local" }),
          {
            status: 404,
            headers: { "X-Sharecut-Error-Code": "source_released" },
          },
        ),
    );

  it("says Play fetches it back, not the service's command", async () => {
    vi.stubGlobal("fetch", answer());
    await expect(loadProxyManifest("/episodes/one")).rejects.toMatchObject({
      code: "source_released",
      message: RELEASED_AUDIO_PRESS_PLAY,
    });
  });

  it("keeps the service's reason when the fetch itself failed", async () => {
    vi.stubGlobal("fetch", answer());
    await expect(
      loadProxyManifest("/episodes/one", "edited", true),
    ).rejects.toMatchObject({
      message: "Run: podcast storage restore-local",
    });
  });
});
