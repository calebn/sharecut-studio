import { afterEach, describe, expect, it, vi } from "vitest";
import {
  isRecordRecoveryBootstrap,
  loadRecordBootstrap,
} from "./recordBootstrap";

const BOOTSTRAP = {
  mode: "record",
  kind: "record",
  token: "rec-tok",
  role: "guest",
  session_id: null,
  capabilities: [],
  episode: { name: "Shot of Truth" },
  room: { recorded_cap: 4, producer_cap: 1 },
  build: { capture: true, monitor: true, upload: true },
  expires_at: null,
};

const RECOVERY_BOOTSTRAP = {
  mode: "record_recovery",
  kind: "record",
  token: "recover-tok",
  role: "recovery",
  session_id: "sess-1",
  participant_id: "p_guest",
  participant_name: "Ava",
  capabilities: ["recover"],
  episode: { name: "Shot of Truth" },
  build: { capture: false, monitor: false, upload: true },
  takes: [
    { take_index: 0, recording_ms: 42_000, stopped_wall_ms: 1_700_000_000_000 },
  ],
  uploads: { session_id: "sess-1", segments: [] },
  expires_at: "2026-12-11T00:00:00Z",
};

function stubFetch(response: () => Promise<Response>) {
  vi.stubGlobal("fetch", vi.fn(response));
}

function reply(status: number, body: string, code?: string) {
  return () =>
    Promise.resolve(
      new Response(body, {
        status,
        headers: code ? { "X-Sharecut-Error-Code": code } : {},
      }),
    );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("loadRecordBootstrap", () => {
  it("fixes when the relay credentials expire as the answer arrives, on this device's clock", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: 50_000_000 });
    try {
      stubFetch(
        reply(200, JSON.stringify({ mode: "record", ice_expires_in_ms: 9000 })),
      );
      const { bootstrap } = await loadRecordBootstrap("rec-tok");
      expect(bootstrap).toMatchObject({ iceExpiresAtMs: 50_009_000 });
    } finally {
      vi.useRealTimers();
    }
  });

  it("types a request that never got an answer as network", async () => {
    stubFetch(() => Promise.reject(new TypeError("Failed to fetch")));
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "network",
    });
  });

  it.each([
    [404, '{"detail":"share not found"}', "share_not_found"],
    [403, '{"detail":"token mismatch"}', "share_token_mismatch"],
    [410, '{"detail":"gone"}', undefined],
  ])("types a refused link as not-found (%i)", async (status, body, code) => {
    stubFetch(reply(status, body, code));
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "not-found",
    });
  });

  it.each([
    [500, "boom"],
    [503, '{"detail":"host offline"}'],
    [504, "timeout"],
    [429, "slow down"],
    [408, "timeout"],
  ])("types an answer that may change as server (%i)", async (status, body) => {
    stubFetch(reply(status, body));
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "server",
    });
  });

  it("types a 2xx whose body is not JSON as network", async () => {
    stubFetch(reply(200, "<html>"));
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "network",
    });
  });

  it("types a 2xx whose body stream breaks as network", async () => {
    stubFetch(() => {
      const body = new ReadableStream({
        start(controller) {
          controller.error(new TypeError("network error"));
        },
      });
      return Promise.resolve(new Response(body, { status: 200 }));
    });
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "network",
    });
  });

  it("types a 503 whose text says invalid as server, not not-found", async () => {
    stubFetch(reply(503, '{"detail":"invalid token"}'));
    await expect(loadRecordBootstrap("rec-tok")).resolves.toEqual({
      bootstrap: null,
      failure: "server",
    });
  });

  it("returns the bootstrap and no failure on success", async () => {
    stubFetch(reply(200, JSON.stringify(BOOTSTRAP)));
    const outcome = await loadRecordBootstrap("rec-tok");
    expect(outcome.failure).toBeNull();
    expect(outcome.bootstrap?.episode.name).toBe("Shot of Truth");
    expect(isRecordRecoveryBootstrap(outcome.bootstrap)).toBe(false);
  });

  it.each([false, true])(
    "preserves video_enabled=%s on live bootstrap responses",
    async (videoEnabled) => {
      stubFetch(
        reply(
          200,
          JSON.stringify({ ...BOOTSTRAP, video_enabled: videoEnabled }),
        ),
      );
      const outcome = await loadRecordBootstrap("rec-tok");
      expect(outcome.failure).toBeNull();
      expect(isRecordRecoveryBootstrap(outcome.bootstrap)).toBe(false);
      if (outcome.bootstrap && !isRecordRecoveryBootstrap(outcome.bootstrap)) {
        expect(outcome.bootstrap.video_enabled).toBe(videoEnabled);
      }
    },
  );

  it("discriminates record_recovery bootstrap payloads cleanly", async () => {
    stubFetch(reply(200, JSON.stringify(RECOVERY_BOOTSTRAP)));
    const outcome = await loadRecordBootstrap("recover-tok");
    expect(outcome.failure).toBeNull();
    expect(isRecordRecoveryBootstrap(outcome.bootstrap)).toBe(true);
    if (isRecordRecoveryBootstrap(outcome.bootstrap)) {
      expect(outcome.bootstrap.session_id).toBe("sess-1");
      expect(outcome.bootstrap.participant_id).toBe("p_guest");
      expect(outcome.bootstrap.participant_name).toBe("Ava");
      expect(outcome.bootstrap.capabilities).toEqual(["recover"]);
      expect(outcome.bootstrap.build).toEqual({
        capture: false,
        monitor: false,
        upload: true,
      });
      expect(outcome.bootstrap.takes).toHaveLength(1);
    }
  });

  it("rethrows an abort", async () => {
    const controller = new AbortController();
    controller.abort();
    stubFetch(() => Promise.reject(new DOMException("Aborted", "AbortError")));
    await expect(
      loadRecordBootstrap("rec-tok", controller.signal),
    ).rejects.toMatchObject({ name: "AbortError" });
  });
});
