import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { shareProjectKey } from "../shareMode";
import { at, first } from "../test/at";
import { DEFAULT_ICE_SERVERS } from "../utils/icePolicy";
import {
  createHostRecordRoom,
  createHostShare,
  landHostRecordSession,
  loadGuestIceServers,
  loadHostIceServers,
  loadHostRecordSessions,
  loadHostRecordState,
  mintRecordRecoveryLink,
  restoreHostRoom,
  restoreHostShare,
  restoreRefusal,
  revokeHostRoom,
  revokeHostShare,
  revokeRecordRecoveryLink,
} from "./sharesRecord";

const hostFetch = vi.fn();

describe("createHostShare", () => {
  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("preserves the typed stale-mix conflict for recovery callers", async () => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ detail: "Refresh the mix first." }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "stale_mix" },
      }),
    );

    await expect(
      createHostShare("/tmp/episode.sharecut", { role: "commenter" }),
    ).rejects.toMatchObject({
      name: "ApiError",
      code: "stale_mix",
      status: 409,
      message: "Refresh the mix first.",
    });
  });
});

describe("loadHostRecordSessions", () => {
  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("returns the sessions list from the host route", async () => {
    const sessions = [
      {
        session_id: "aaaaaaaaaaaa",
        number: 1,
        planned_number: 1,
        name: null,
        state: "ended",
        target_kind: "end",
        takes: [{ take_index: 0, recording_ms: 3000 }],
        participants: [],
        landed: true,
        ended_at: "2026-01-02T00:00:00+00:00",
      },
    ];
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ sessions }), { status: 200 }),
    );

    await expect(
      loadHostRecordSessions("/tmp/ep isode.sharecut"),
    ).resolves.toEqual(sessions);
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/sessions?path=%2Ftmp%2Fep%20isode.sharecut",
    );
  });

  it("returns no sessions for a guest share without asking the host route", async () => {
    await expect(
      loadHostRecordSessions(shareProjectKey("tok")),
    ).resolves.toEqual([]);
    expect(hostFetch).not.toHaveBeenCalled();
  });

  it("normalizes participants whose optional recovery fields are omitted", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          sessions: [
            {
              session_id: "bbbbbbbbbbbb",
              number: 2,
              planned_number: 2,
              name: null,
              state: "ended",
              target_kind: null,
              takes: [{ take_index: 0, recording_ms: 4000 }],
              participants: [
                {
                  participant_id: "p_ava",
                  display_name: "Ava",
                  role: "guest",
                  track_id: "t_ava",
                },
              ],
              landed: true,
              ended_at: "2026-01-02T00:00:00+00:00",
            },
          ],
        }),
        { status: 200 },
      ),
    );

    const session = first(
      await loadHostRecordSessions("/tmp/episode.sharecut"),
    );
    expect(session.participants).toEqual([
      {
        participant_id: "p_ava",
        display_name: "Ava",
        role: "guest",
        track_id: "t_ava",
        recovery_status: "received",
        missing_takes: [],
        landed_takes: [],
        land_failed_takes: [],
        not_recorded_takes: [],
        held_takes: [],
        inbox: [],
        absent_takes: [],
        partly_absent_takes: [],
        conflict_reason: null,
        recovery_link: null,
        room_tone: null,
      },
    ]);
  });

  it("keeps the room-tone bed a participant's session kept", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          sessions: [
            {
              session_id: "rec-a",
              number: 1,
              planned_number: 1,
              name: null,
              state: "ended",
              target_kind: null,
              takes: [],
              participants: [
                {
                  participant_id: "p_ava",
                  display_name: "Ava",
                  role: "guest",
                  track_id: "t_ava",
                  room_tone: { state: "saved", track_id: "t_ava" },
                },
              ],
              landed: true,
              ended_at: null,
            },
          ],
        }),
        { status: 200 },
      ),
    );

    const session = first(
      await loadHostRecordSessions("/tmp/episode.sharecut"),
    );
    expect(session.participants[0]?.room_tone).toEqual({
      state: "saved",
      track_id: "t_ava",
    });
  });

  it("surfaces a failed response as an ApiError", async () => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ detail: "nope" }), { status: 500 }),
    );

    await expect(
      loadHostRecordSessions("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({ name: "ApiError", status: 500 });
  });
});

describe("createHostRecordRoom", () => {
  const link = (role: string) => ({
    token: `${role}-token`,
    url: `https://example.test/rec/${role}-token`,
    kind: "record",
    record_role: role,
    session_id: "new-room",
  });
  const room = {
    session_id: "new-room",
    guest: link("guest"),
    producer: link("producer"),
  };

  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("returns the room with no stale sessions when every earlier link was revoked", async () => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ room }), { status: 200 }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).resolves.toEqual({ ...room, linksStale: false });
  });

  it("treats a stale-links 409 as a made room", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: {
            error: "record_stale_links",
            message: "New record room new-room is ready",
            room,
            stale_session_ids: ["old-1", "old-2"],
          },
        }),
        {
          status: 409,
          headers: { "X-Sharecut-Error-Code": "record_stale_links" },
        },
      ),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).resolves.toEqual({ ...room, linksStale: true });
  });

  it("treats a stale-links 409 with no session ids as a made room too", async () => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ detail: { room } }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "record_stale_links" },
      }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).resolves.toEqual({ ...room, linksStale: true });
  });

  it("treats an unverified stale-links 409 with an empty id list as a made room", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: { room, stale_session_ids: [], unverified: true },
        }),
        {
          status: 409,
          headers: { "X-Sharecut-Error-Code": "record_stale_links" },
        },
      ),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).resolves.toEqual({ ...room, linksStale: true });
  });

  it("still rejects any other conflict, and a stale-links body without a room", async () => {
    hostFetch.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "A room is already open." }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "record_room_unavailable" },
      }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({ code: "record_room_unavailable" });

    hostFetch.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: { room } }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "record_room_unavailable" },
      }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({ code: "record_room_unavailable" });

    hostFetch.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: { room } }), {
        status: 500,
        headers: { "X-Sharecut-Error-Code": "record_stale_links" },
      }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({ status: 500 });

    hostFetch.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: { stale_session_ids: ["old"] } }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "record_stale_links" },
      }),
    );
    await expect(
      createHostRecordRoom("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({ code: "record_stale_links" });
  });

  it("omits with_video by default or when false, and sends with_video: true only when requested", async () => {
    hostFetch.mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({ room }), { status: 200 })),
    );

    await createHostRecordRoom("/tmp/episode.sharecut");
    await createHostRecordRoom("/tmp/episode.sharecut", null, {
      withVideo: false,
    });
    await createHostRecordRoom(
      "/tmp/episode.sharecut",
      "2026-12-31T00:00:00Z",
      {
        withVideo: true,
      },
    );

    const bodies = hostFetch.mock.calls.map((call) =>
      JSON.parse((at(call, 1) as { body: string }).body),
    );
    expect(bodies[0]).toEqual({
      path: "/tmp/episode.sharecut",
      expires_at: null,
    });
    expect("with_video" in (bodies[0] as object)).toBe(false);
    expect(bodies[1]).toEqual({
      path: "/tmp/episode.sharecut",
      expires_at: null,
    });
    expect("with_video" in (bodies[1] as object)).toBe(false);
    expect(bodies[2]).toEqual({
      path: "/tmp/episode.sharecut",
      expires_at: "2026-12-31T00:00:00Z",
      with_video: true,
    });
  });
});

describe("host revoke and restore", () => {
  const project = "/tmp/episode.sharecut";
  const json = (body: unknown, status = 200, code?: string) =>
    new Response(JSON.stringify(body), {
      status,
      headers: code ? { "X-Sharecut-Error-Code": code } : {},
    });
  const sent = (call = 0) => ({
    url: String(first(at(hostFetch.mock.calls, call))),
    body: JSON.parse(String(at(at(hostFetch.mock.calls, call), 1).body)),
  });

  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("revokes for good by default and reports no undo window", async () => {
    hostFetch.mockResolvedValue(json({ revoked: true, token: "tok" }));

    await expect(revokeHostShare(project, "tok")).resolves.toEqual({
      restorableUntil: null,
      restoreMs: null,
      notRestorable: 0,
    });
    expect(sent().url).toContain("/api/shares/tok/revoke");
    expect(sent().body).toEqual({ path: project });
  });

  it("asks for a restorable revoke and returns the server's remaining time", async () => {
    hostFetch.mockResolvedValue(
      json({
        revoked: true,
        token: "tok",
        restorable_until: "2030-01-01T00:00:10+00:00",
        restore_ms: 9800,
      }),
    );

    await expect(
      revokeHostShare(project, "tok", { restorable: true }),
    ).resolves.toEqual({
      restorableUntil: "2030-01-01T00:00:10+00:00",
      restoreMs: 9800,
      notRestorable: 0,
    });
    expect(sent().body).toEqual({ path: project, restorable: true });
  });

  it("maps the room's not_restorable count, and 0 when it is missing", async () => {
    const body = {
      session_id: "r1",
      revoked: ["g", "p"],
      restorable_until: "2030-01-01T00:00:10+00:00",
      restore_ms: 10000,
    };
    hostFetch.mockResolvedValueOnce(json({ ...body, not_restorable: 2 }));
    await expect(
      revokeHostRoom(project, "r1", { restorable: true }),
    ).resolves.toMatchObject({ notRestorable: 2 });
    hostFetch.mockResolvedValueOnce(json(body));
    await expect(
      revokeHostRoom(project, "r1", { restorable: true }),
    ).resolves.toMatchObject({ notRestorable: 0 });
  });

  it("asks for a restorable room revoke", async () => {
    hostFetch.mockResolvedValue(
      json({
        session_id: "room a",
        revoked: ["g", "p"],
        restorable_until: "2030-01-01T00:00:10+00:00",
        restore_ms: 10000,
      }),
    );

    await expect(
      revokeHostRoom(project, "room a", { restorable: true }),
    ).resolves.toMatchObject({ restoreMs: 10000 });
    expect(sent().url).toContain("/api/shares/rooms/room%20a/revoke");
    expect(sent().body).toEqual({ path: project, restorable: true });
  });

  it("restores a link and a room with a POST naming the project", async () => {
    hostFetch.mockResolvedValue(json({ restored: true, token: "tok" }));
    await restoreHostShare(project, "tok");
    hostFetch.mockResolvedValue(json({ session_id: "r1", restored: ["g"] }));
    await restoreHostRoom(project, "r1");

    expect(sent(0).url).toContain("/api/shares/tok/restore");
    expect(sent(1).url).toContain("/api/shares/rooms/r1/restore");
    expect(sent(1).body).toEqual({ path: project });
  });

  it.each([
    [410, "restore_window_closed"],
    [409, "record_room_conflict"],
  ])("types the %i %s refusal", async (status, code) => {
    hostFetch.mockResolvedValue(json({ detail: "refused" }, status, code));

    const error = await restoreHostRoom(project, "r1").catch((e) => e);

    expect(error).toMatchObject({ name: "ApiError", status, code });
    expect(restoreRefusal(error)).toBe(code);
  });

  it("does not read another failure as a restore refusal", async () => {
    hostFetch.mockResolvedValue(json({ detail: "boom" }, 500, "internal"));
    const error = await restoreHostShare(project, "tok").catch((e) => e);

    expect(restoreRefusal(error)).toBeNull();
    expect(restoreRefusal(new Error("x"))).toBeNull();
  });

  it("does not read a known code with the wrong status as a refusal", async () => {
    hostFetch.mockResolvedValue(
      json({ detail: "odd" }, 500, "restore_window_closed"),
    );
    const error = await restoreHostShare(project, "tok").catch((e) => e);

    expect(restoreRefusal(error)).toBeNull();
  });

  it("refuses to manage links for a guest share without asking the host", async () => {
    const guest = shareProjectKey("tok");
    await expect(restoreHostShare(guest, "tok")).rejects.toThrow(
      "not available for shared guests",
    );
    await expect(restoreHostRoom(guest, "r1")).rejects.toThrow(
      "not available for shared guests",
    );
    expect(hostFetch).not.toHaveBeenCalled();
  });
});

describe("host record recovery API", () => {
  const project = "/tmp/ep isode.sharecut";

  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("mints a recovery link and returns the compact link shape", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          recovery_link: {
            id: "sh_1",
            token: "minted-tok",
            url: "https://share.example.test/rec/minted-tok",
            expires_at: "2026-12-11T00:00:00+00:00",
            role: "recovery",
            extra_ignored: true,
          },
        }),
        { status: 200 },
      ),
    );

    await expect(
      mintRecordRecoveryLink(project, "sess-1", "p_ava"),
    ).resolves.toEqual({
      id: "sh_1",
      token: "minted-tok",
      url: "https://share.example.test/rec/minted-tok",
      expires_at: "2026-12-11T00:00:00+00:00",
    });
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/sessions/sess-1/recovery-link",
    );
    expect(at(first(hostFetch.mock.calls), 1).method).toBe("POST");
    expect(JSON.parse(String(at(first(hostFetch.mock.calls), 1).body))).toEqual(
      {
        path: project,
        participant_id: "p_ava",
      },
    );
  });

  it("revokes a recovery link via DELETE with encoded path", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          session_id: "sess-1",
          participant_id: "p_ava",
          revoked: ["minted-tok"],
        }),
        { status: 200 },
      ),
    );

    await expect(
      revokeRecordRecoveryLink(project, "sess-1", "p_ava"),
    ).resolves.toBeUndefined();
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/sessions/sess-1/recovery-link/p_ava?path=%2Ftmp%2Fep%20isode.sharecut",
    );
    expect(at(first(hostFetch.mock.calls), 1).method).toBe("DELETE");
  });

  it("lands a session with conflict_mode and optional participant/take filters", async () => {
    hostFetch.mockResolvedValue(
      new Response(
        JSON.stringify({
          clips: [{ id: "c1" }],
          conflicts: [
            {
              take_index: 0,
              participant_id: "p_ava",
              segment_index: 0,
              reason: "partial_already_placed",
            },
          ],
        }),
        { status: 200 },
      ),
    );

    await expect(
      landHostRecordSession(project, "sess-1", {
        conflictMode: "replace",
        participantId: "p_ava",
        takeIndex: 0,
      }),
    ).resolves.toEqual({
      clips: [{ id: "c1" }],
      conflicts: [
        {
          take_index: 0,
          participant_id: "p_ava",
          segment_index: 0,
          reason: "partial_already_placed",
        },
      ],
      roomToneAsks: [],
    });
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/sessions/sess-1/land",
    );
    expect(at(first(hostFetch.mock.calls), 1).method).toBe("POST");
    expect(JSON.parse(String(at(first(hostFetch.mock.calls), 1).body))).toEqual(
      {
        path: project,
        conflict_mode: "replace",
        participant_id: "p_ava",
        take_index: 0,
      },
    );
  });

  it("refuses recovery API calls for a guest share without calling fetch", async () => {
    const guest = shareProjectKey("tok");
    await expect(
      mintRecordRecoveryLink(guest, "sess-1", "p_ava"),
    ).rejects.toThrow("host-only");
    await expect(
      revokeRecordRecoveryLink(guest, "sess-1", "p_ava"),
    ).rejects.toThrow("host-only");
    await expect(
      landHostRecordSession(guest, "sess-1", { conflictMode: "add" }),
    ).rejects.toThrow("host-only");
    expect(hostFetch).not.toHaveBeenCalled();
  });

  it("surfaces recovery API failures as ApiError", async () => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ detail: "forbidden" }), {
        status: 403,
        headers: { "X-Sharecut-Error-Code": "record_recovery_forbidden" },
      }),
    );

    await expect(
      mintRecordRecoveryLink(project, "sess-1", "p_ava"),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 403,
      code: "record_recovery_forbidden",
    });
  });
});

describe("loadHostRecordState", () => {
  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("returns null on 204 No Content without parsing a body", async () => {
    hostFetch.mockResolvedValue(new Response(null, { status: 204 }));

    await expect(
      loadHostRecordState("/tmp/ep isode.sharecut"),
    ).resolves.toBeNull();
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/state?path=%2Ftmp%2Fep%20isode.sharecut",
    );
  });

  it("returns the snapshot on 200", async () => {
    const snapshot = {
      session_id: "sess-1",
      state: "lobby",
      take_index: -1,
      recording_ms: 0,
      participants: [],
    };
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify(snapshot), { status: 200 }),
    );

    await expect(loadHostRecordState("/tmp/episode.sharecut")).resolves.toEqual(
      snapshot,
    );
  });

  it("returns null for a guest share without calling fetch", async () => {
    await expect(
      loadHostRecordState(shareProjectKey("tok")),
    ).resolves.toBeNull();
    expect(hostFetch).not.toHaveBeenCalled();
  });

  it.each([404, 500])("throws ApiError on %i responses", async (status) => {
    hostFetch.mockResolvedValue(
      new Response(JSON.stringify({ detail: "failed" }), {
        status,
        headers:
          status === 404
            ? { "X-Sharecut-Error-Code": "record_room_not_found" }
            : {},
      }),
    );

    await expect(
      loadHostRecordState("/tmp/episode.sharecut"),
    ).rejects.toMatchObject({
      name: "ApiError",
      status,
    });
  });
});

describe("loadHostIceServers & loadGuestIceServers", () => {
  beforeEach(() => {
    hostFetch.mockReset();
    vi.stubGlobal("fetch", hostFetch);
    vi.useFakeTimers({ toFake: ["Date"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("loads host ICE servers from /api/record/ice-servers and falls back cleanly on errors", async () => {
    const expiresAtMs = Date.now() + 3_600_000;
    hostFetch.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ice_servers: [
            { urls: ["stun:stun.example.test:3478"] },
            {
              urls: ["turns:turn.example.test:443?transport=tcp"],
              username: "u1",
              credential: "c1",
            },
          ],
          expires_in_ms: 3_600_000,
          has_turn: true,
          live_media: "sfu",
        }),
        { status: 200 },
      ),
    );

    const loaded = await loadHostIceServers("/tmp/ep isode.sharecut");
    expect(loaded).toEqual({
      iceServers: [
        { urls: ["stun:stun.example.test:3478"] },
        {
          urls: ["turns:turn.example.test:443?transport=tcp"],
          username: "u1",
          credential: "c1",
        },
      ],
      expiresAtMs,
      hasTurn: true,
      liveMedia: "sfu",
      ok: true,
    });
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/record/ice-servers?path=%2Ftmp%2Fep%20isode.sharecut",
    );

    // Guest share key skips host endpoint and falls back to STUN-only.
    hostFetch.mockClear();
    await expect(loadHostIceServers(shareProjectKey("tok"))).resolves.toEqual({
      iceServers: DEFAULT_ICE_SERVERS,
      expiresAtMs: null,
      hasTurn: false,
      liveMedia: null,
      ok: false,
    });
    expect(hostFetch).not.toHaveBeenCalled();

    // Non-abort HTTP or network failure falls back to STUN-only.
    hostFetch.mockResolvedValueOnce(new Response("missing", { status: 404 }));
    await expect(loadHostIceServers("/tmp/ep.sharecut")).resolves.toEqual({
      iceServers: DEFAULT_ICE_SERVERS,
      expiresAtMs: null,
      hasTurn: false,
      liveMedia: null,
      ok: false,
    });

    // AbortError is re-thrown.
    hostFetch.mockRejectedValueOnce(new DOMException("aborted", "AbortError"));
    await expect(loadHostIceServers("/tmp/ep.sharecut")).rejects.toMatchObject({
      name: "AbortError",
    });
  });

  it("loads guest ICE servers from /api/rec/{token}/ice-servers and falls back on failure", async () => {
    const expiresAtMs = Date.now() + 1_800_000;
    hostFetch.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ice_servers: [
            { urls: ["stun:stun.example.test:3478"] },
            {
              urls: ["turn:turn.example.test:3478?transport=udp"],
              username: "g1",
              credential: "gc1",
            },
          ],
          expires_in_ms: 1_800_000,
          has_turn: true,
        }),
        { status: 200 },
      ),
    );

    const loaded = await loadGuestIceServers("guest-tok");
    expect(loaded).toEqual({
      iceServers: [
        { urls: ["stun:stun.example.test:3478"] },
        {
          urls: ["turn:turn.example.test:3478?transport=udp"],
          username: "g1",
          credential: "gc1",
        },
      ],
      expiresAtMs,
      hasTurn: true,
      // An older host says nothing about how live media travels.
      liveMedia: null,
      ok: true,
    });
    expect(String(first(first(hostFetch.mock.calls)))).toContain(
      "/api/rec/guest-tok/ice-servers",
    );

    hostFetch.mockResolvedValueOnce(new Response("forbidden", { status: 403 }));
    await expect(loadGuestIceServers("guest-tok")).resolves.toEqual({
      iceServers: DEFAULT_ICE_SERVERS,
      expiresAtMs: null,
      hasTurn: false,
      liveMedia: null,
      ok: false,
    });

    hostFetch.mockRejectedValueOnce(new DOMException("aborted", "AbortError"));
    await expect(loadGuestIceServers("guest-tok")).rejects.toMatchObject({
      name: "AbortError",
    });
  });
});
