import { hostFetch } from "../api/documentTransport";
import type {
  InboxItem,
  LandConflictMode,
  LandConflictReason,
  RecordSessionParticipant,
  RecordSessionSummary,
  RecordSnapshot,
  RecoveryLink,
} from "../record/types";
import {
  copyUploadBody,
  recordUploadSearchParams,
} from "../record/upload/params";
import type { RecordUploadTransport } from "../record/upload/transport";
import { isShareProjectKey } from "../shareMode";
import type {
  RoomRevokeResponse,
  ShareRevokeResponse,
} from "../types/project.generated";
import type {
  HostRecordRoom,
  HostShareRow,
  HostSharesResponse,
  MintedRecordRoom,
  ShareRole,
} from "../types/shares";
import { ApiError, isAbortError, readApiFailure } from "../utils/apiError";
import { resolveEffectiveIceServers } from "../utils/icePolicy";
import { apiFetch, HOST_KEY, recordProjectKey } from "./http";

export async function listHostShares(
  projectPath: string,
): Promise<HostSharesResponse> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(HOST_KEY, {
    host: `/api/shares?path=${encodeURIComponent(projectPath)}`,
  });
  return res.json() as Promise<HostSharesResponse>;
}

export type CreateHostShareBody =
  | {
      listen: true;
    }
  | {
      listen?: false;
      role: ShareRole;
      with_mcp?: boolean;
      /** Play the current version for good instead of following the latest. */
      freeze?: boolean;
      review_version_id?: string | null;
    };

export async function createHostShare(
  projectPath: string,
  body: CreateHostShareBody,
): Promise<HostShareRow> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/shares" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, ...body }),
    },
  );
  const data = (await res.json()) as { share: HostShareRow };
  return data.share;
}

export type HostListenUpdate = {
  share: HostShareRow;
  previousVersionId: string;
  reviewVersionId: string;
  restorableUntil: string | null;
  restoreMs: number | null;
  changed: boolean;
};

export type HostListenUndo = {
  restored: boolean;
  token: string;
  reviewVersionId: string;
  share: HostShareRow;
};

const LISTEN_REFUSAL_MESSAGES: ReadonlyMap<string, string> = new Map([
  ["no_export", "Export the episode first, then make the link."],
  [
    "stale_export",
    "The export needs redoing. Export again, then make the link.",
  ],
  ["export_running", "Wait for the export to finish, then make the link."],
  ["frozen_review_view_unavailable", "This published version isn't available."],
  [
    "not_listen_link",
    "Only the episode listen link can be updated to a new export.",
  ],
  ["listen_conflicts", "This episode already has a listen link."],
]);

export function listenActionMessage(err: unknown): string | null {
  if (!(err instanceof ApiError) || err.code === null) return null;
  return LISTEN_REFUSAL_MESSAGES.get(err.code) ?? null;
}

export async function pauseHostShare(
  projectPath: string,
  shareToken: string,
  paused: boolean,
): Promise<{ share: HostShareRow }> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/${encodeURIComponent(shareToken)}/pause` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, paused }),
    },
  );
  return (await res.json()) as { share: HostShareRow };
}

export async function updateHostListenLink(
  projectPath: string,
  shareToken: string,
  options: HostRevokeOptions = { restorable: true },
): Promise<HostListenUpdate> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/${encodeURIComponent(shareToken)}/listen-update` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        restorable: options.restorable ?? true,
      }),
    },
  );
  const data = (await res.json()) as {
    share: HostShareRow;
    previous_version_id: string;
    review_version_id: string;
    restorable_until?: string | null;
    restore_ms?: number | null;
    changed: boolean;
  };
  return {
    share: data.share,
    previousVersionId: data.previous_version_id,
    reviewVersionId: data.review_version_id,
    restorableUntil: data.restorable_until ?? null,
    restoreMs: data.restore_ms ?? null,
    changed: data.changed,
  };
}

export async function undoHostListenLink(
  projectPath: string,
  shareToken: string,
): Promise<HostListenUndo> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/${encodeURIComponent(shareToken)}/listen-undo` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
  const data = (await res.json()) as {
    restored: boolean;
    token: string;
    review_version_id: string;
    share: HostShareRow;
  };
  return {
    restored: data.restored,
    token: data.token,
    reviewVersionId: data.review_version_id,
    share: data.share,
  };
}

/** `restoreMs` is the server's remaining undo window; null for a final revoke. */
export type HostRevoked = {
  restorableUntil: string | null;
  restoreMs: number | null;
  /** Links of an ended room that Undo will not bring back (a count, never tokens). */
  notRestorable: number;
};

export type HostRevokeOptions = {
  restorable?: boolean;
};

function revoked(body: ShareRevokeResponse | RoomRevokeResponse): HostRevoked {
  return {
    restorableUntil: body.restorable_until ?? null,
    restoreMs: body.restore_ms ?? null,
    notRestorable: "not_restorable" in body ? (body.not_restorable ?? 0) : 0,
  };
}

const RESTORE_REFUSAL_STATUS = {
  restore_window_closed: 410,
  share_expired: 410,
  record_room_conflict: 409,
  listen_conflicts: 409,
  share_not_found: 404,
  record_room_not_found: 404,
} as const;

export type RestoreRefusalCode = keyof typeof RESTORE_REFUSAL_STATUS;

export function restoreRefusal(error: unknown): RestoreRefusalCode | null {
  if (!(error instanceof ApiError) || error.code === null) return null;
  if (!Object.hasOwn(RESTORE_REFUSAL_STATUS, error.code)) return null;
  const code = error.code as RestoreRefusalCode;
  return RESTORE_REFUSAL_STATUS[code] === error.status ? code : null;
}

export async function revokeHostShare(
  projectPath: string,
  shareToken: string,
  options: HostRevokeOptions = {},
): Promise<HostRevoked> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/${encodeURIComponent(shareToken)}/revoke` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        ...(options.restorable ? { restorable: true } : {}),
      }),
    },
  );
  return revoked((await res.json()) as ShareRevokeResponse);
}

/** Undo a restorable revoke. Rejects with an ApiError; read it with `restoreRefusal`. */
export async function restoreHostShare(
  projectPath: string,
  shareToken: string,
): Promise<void> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  await apiFetch(
    HOST_KEY,
    { host: `/api/shares/${encodeURIComponent(shareToken)}/restore` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
}

const RECORD_STALE_LINKS_CODE = "record_stale_links";

/**
 * The new room a refused mint still made. The server answers 409 `record_stale_links` when the
 * room exists but an earlier room's links could not all be revoked; the room and the old
 * session ids ride in the body. Null for any other failure.
 */
function staleLinksRoom(error: unknown): MintedRecordRoom | null {
  if (
    !(error instanceof ApiError) ||
    error.status !== 409 ||
    error.code !== RECORD_STALE_LINKS_CODE
  ) {
    return null;
  }
  const body = error.body as { detail?: { room?: HostRecordRoom } } | null;
  const room = body?.detail?.room;
  if (!room?.session_id || !room.guest || !room.producer) return null;
  return { ...room, linksStale: true };
}

export type CreateHostRecordRoomOptions = {
  readonly withVideo?: boolean;
};

export async function createHostRecordRoom(
  projectPath: string,
  expiresAt?: string | null,
  options?: CreateHostRecordRoomOptions,
): Promise<MintedRecordRoom> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  try {
    const payload: Record<string, unknown> = {
      path: projectPath,
      expires_at: expiresAt ?? null,
    };
    if (options?.withVideo === true) {
      payload.with_video = true;
    }
    const res = await apiFetch(
      HOST_KEY,
      { host: "/api/shares/record" },
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    );
    const data = (await res.json()) as { room: HostRecordRoom };
    return { ...data.room, linksStale: false };
  } catch (error) {
    const made = staleLinksRoom(error);
    if (made) return made;
    throw error;
  }
}

export async function replaceHostRecordInvite(
  projectPath: string,
  sourceToken: string,
): Promise<HostShareRow> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/record/${encodeURIComponent(sourceToken)}/replace` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
  const data = (await res.json()) as { share: HostShareRow };
  return data.share;
}

export async function loadHostRecordState(
  projectPath: string,
): Promise<RecordSnapshot | null> {
  if (isShareProjectKey(projectPath)) {
    return null;
  }
  const res = await hostFetch(
    `/api/record/state?path=${encodeURIComponent(projectPath)}`,
  );
  if (res.status === 204) {
    return null;
  }
  if (!res.ok) {
    throw await readApiFailure(res);
  }
  return res.json() as Promise<RecordSnapshot>;
}

type RawRecordSessionParticipant = Omit<
  RecordSessionParticipant,
  | "recovery_status"
  | "missing_takes"
  | "landed_takes"
  | "land_failed_takes"
  | "not_recorded_takes"
  | "held_takes"
  | "inbox"
  | "absent_takes"
  | "partly_absent_takes"
  | "conflict_reason"
  | "recovery_link"
  | "room_tone"
> &
  Partial<
    Pick<
      RecordSessionParticipant,
      | "recovery_status"
      | "missing_takes"
      | "landed_takes"
      | "land_failed_takes"
      | "not_recorded_takes"
      | "held_takes"
      | "inbox"
      | "absent_takes"
      | "partly_absent_takes"
      | "conflict_reason"
      | "recovery_link"
      | "room_tone"
    >
  >;

function normalizeSessionParticipant(
  participant: RawRecordSessionParticipant,
): RecordSessionParticipant {
  return {
    ...participant,
    recovery_status: participant.recovery_status ?? "received",
    missing_takes: participant.missing_takes ?? [],
    landed_takes: participant.landed_takes ?? [],
    land_failed_takes: participant.land_failed_takes ?? [],
    not_recorded_takes: participant.not_recorded_takes ?? [],
    held_takes: participant.held_takes ?? [],
    inbox: participant.inbox ?? [],
    absent_takes: participant.absent_takes ?? [],
    partly_absent_takes: participant.partly_absent_takes ?? [],
    conflict_reason: participant.conflict_reason ?? null,
    recovery_link: participant.recovery_link ?? null,
    room_tone: participant.room_tone ?? null,
  };
}

/** The host's record-session list with what waits in temporary storage. */
export type HostRecordFeed = {
  sessions: RecordSessionSummary[];
  /** Items no listed person matches. */
  inboxOther: InboxItem[];
  inboxCheckedAt: string | null;
};

export async function loadHostRecordFeed(
  projectPath: string,
): Promise<HostRecordFeed> {
  if (isShareProjectKey(projectPath)) {
    return { sessions: [], inboxOther: [], inboxCheckedAt: null };
  }
  const res = await hostFetch(
    `/api/record/sessions?path=${encodeURIComponent(projectPath)}`,
  );
  if (!res.ok) {
    throw await readApiFailure(res);
  }
  const data = (await res.json()) as {
    sessions: (Omit<RecordSessionSummary, "participants"> & {
      participants: RawRecordSessionParticipant[];
    })[];
    inbox_other?: InboxItem[];
    inbox_checked_at?: string | null;
  };
  return {
    sessions: data.sessions.map((session) => ({
      ...session,
      participants: session.participants.map(normalizeSessionParticipant),
    })),
    inboxOther: data.inbox_other ?? [],
    inboxCheckedAt: data.inbox_checked_at ?? null,
  };
}

export async function loadHostRecordSessions(
  projectPath: string,
): Promise<RecordSessionSummary[]> {
  return (await loadHostRecordFeed(projectPath)).sessions;
}

function requireHost(projectPath: string): void {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Recording recovery is host-only");
  }
}

/** The guest's active recovery link for a session, made now when none is active (the server keeps one per person). */
export async function mintRecordRecoveryLink(
  projectPath: string,
  sessionId: string,
  participantId: string,
): Promise<RecoveryLink> {
  requireHost(projectPath);
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/record/sessions/${encodeURIComponent(sessionId)}/recovery-link`,
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        participant_id: participantId,
      }),
    },
  );
  const data = (await res.json()) as { recovery_link: RecoveryLink };
  const { id, token, url, expires_at } = data.recovery_link;
  return { id, token, url, expires_at };
}

/** Stops a guest's recovery link from opening; the tokens it ended are not returned. */
export async function revokeRecordRecoveryLink(
  projectPath: string,
  sessionId: string,
  participantId: string,
): Promise<void> {
  requireHost(projectPath);
  await apiFetch(
    HOST_KEY,
    {
      host: `/api/record/sessions/${encodeURIComponent(sessionId)}/recovery-link/${encodeURIComponent(participantId)}?path=${encodeURIComponent(projectPath)}`,
    },
    { method: "DELETE" },
  );
}

/** A received take the server could not place, and why. */
export type HostLandConflict = {
  take_index: number;
  participant_id: string;
  segment_index: number;
  reason: LandConflictReason;
};

export type HostSessionLand = {
  clips: unknown[];
  roomToneAsks: unknown[];
  /** What is still unplaced after this land. */
  conflicts: HostLandConflict[];
};

/** Places a session's received audio on the timeline; `add` and `replace` settle a take that has audio there already. */
export async function landHostRecordSession(
  projectPath: string,
  sessionId: string,
  options: {
    conflictMode: LandConflictMode;
    participantId?: string;
    takeIndex?: number;
  },
): Promise<HostSessionLand> {
  requireHost(projectPath);
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/record/sessions/${encodeURIComponent(sessionId)}/land` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        conflict_mode: options.conflictMode,
        ...(options.participantId === undefined
          ? {}
          : { participant_id: options.participantId }),
        ...(options.takeIndex === undefined
          ? {}
          : { take_index: options.takeIndex }),
      }),
    },
  );
  const data = (await res.json()) as Partial<HostSessionLand> & {
    room_tone_asks?: unknown[];
  };
  return {
    clips: data.clips ?? [],
    roomToneAsks: data.room_tone_asks ?? [],
    conflicts: data.conflicts ?? [],
  };
}

export async function postHostRecordCommand(
  projectPath: string,
  commandType: string,
  payload: Record<string, unknown> = {},
): Promise<RecordSnapshot> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Record transport is host-only");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/record/command" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        command_type: commandType,
        payload,
      }),
    },
  );
  return res.json() as Promise<RecordSnapshot>;
}

export function hostRecordUploadTransport(
  projectPath: string,
): RecordUploadTransport {
  return {
    async status(signal) {
      const res = await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?path=${encodeURIComponent(projectPath)}` },
        // Chromium's HTTP cache sends identical GETs one at a time, so this
        // page's other status reader would wait behind this one.
        { signal, cache: "no-store" },
      );
      return res.json();
    },
    async put(args) {
      const q = recordUploadSearchParams({
        ...args,
        extra: { path: projectPath },
      });
      const res = await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?${q.toString()}` },
        {
          method: "POST",
          body: copyUploadBody(args.data),
          signal: args.signal,
        },
      );
      return res.json();
    },
    async revokeRoomTone(signal) {
      const q = new URLSearchParams({
        path: projectPath,
        kind: "room_tone",
      });
      await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?${q.toString()}` },
        {
          method: "DELETE",
          signal,
        },
      );
    },
  };
}

export async function hostLandRecord(projectPath: string): Promise<{
  clips: unknown[];
  align_fallback?: boolean;
  room_tone_asks?: unknown[];
}> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/record/land?path=${encodeURIComponent(projectPath)}` },
    { method: "POST" },
  );
  return res.json();
}

export async function revokeHostRoom(
  projectPath: string,
  sessionId: string,
  options: HostRevokeOptions = {},
): Promise<HostRevoked> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/shares/rooms/${encodeURIComponent(sessionId)}/revoke` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        ...(options.restorable ? { restorable: true } : {}),
      }),
    },
  );
  return revoked((await res.json()) as RoomRevokeResponse);
}

export async function restoreHostRoom(
  projectPath: string,
  sessionId: string,
): Promise<void> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  await apiFetch(
    HOST_KEY,
    { host: `/api/shares/rooms/${encodeURIComponent(sessionId)}/restore` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
}

export type RecordIceServersPayload = {
  iceServers: RTCIceServer[];
  expiresAtMs: number | null;
  hasTurn: boolean;
  /** How the room's live media travels; `null` when the host didn't say. */
  liveMedia: "mesh" | "sfu" | null;
  ok: boolean;
};

type RawIceServersResponse = {
  ice_servers?: unknown;
  expires_in_ms?: unknown;
  has_turn?: unknown;
  live_media?: unknown;
};

function fallbackIceServers(): RecordIceServersPayload {
  return {
    iceServers: resolveEffectiveIceServers(null, null, Date.now()),
    expiresAtMs: null,
    hasTurn: false,
    liveMedia: null,
    ok: false,
  };
}

function parseIceServersResponse(
  raw: RawIceServersResponse | null | undefined,
): RecordIceServersPayload {
  if (!raw || !Array.isArray(raw.ice_servers)) {
    return fallbackIceServers();
  }
  const now = Date.now();
  const expiresAtMs =
    typeof raw.expires_in_ms === "number" && Number.isFinite(raw.expires_in_ms)
      ? now + raw.expires_in_ms
      : null;
  return {
    iceServers: resolveEffectiveIceServers(
      raw.ice_servers as RTCIceServer[],
      expiresAtMs,
      now,
    ),
    expiresAtMs,
    hasTurn: Boolean(raw.has_turn),
    liveMedia:
      raw.live_media === "sfu" || raw.live_media === "mesh"
        ? raw.live_media
        : null,
    ok: true,
  };
}

/** Fetch ephemeral STUN/TURN servers for the host's live recording room. */
export async function loadHostIceServers(
  projectPath: string,
  signal?: AbortSignal,
): Promise<RecordIceServersPayload> {
  if (!projectPath || isShareProjectKey(projectPath)) {
    return fallbackIceServers();
  }
  try {
    const res = await apiFetch(
      HOST_KEY,
      {
        host: `/api/record/ice-servers?path=${encodeURIComponent(projectPath)}`,
      },
      { signal },
    );
    return parseIceServersResponse((await res.json()) as RawIceServersResponse);
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    return fallbackIceServers();
  }
}

/** Refresh ephemeral STUN/TURN servers for a guest or producer in a live recording room. */
export async function loadGuestIceServers(
  token: string,
  signal?: AbortSignal,
): Promise<RecordIceServersPayload> {
  if (!token) {
    return fallbackIceServers();
  }
  try {
    const res = await apiFetch(
      recordProjectKey(token),
      { guest: "/ice-servers" },
      { signal },
    );
    return parseIceServersResponse((await res.json()) as RawIceServersResponse);
  } catch (error) {
    if (isAbortError(error)) {
      throw error;
    }
    return fallbackIceServers();
  }
}
