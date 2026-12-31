import type { SessionState } from "../types/session";

export interface AppliedCursor {
  serverSeq: number;
  commandId: string | null;
}

/**
 * Viewer→viewer discrete UI sync (selection/mode/mute). Transport play/pause is
 * local-authoritative; only agents may remotely drive is_playing (Figma-style:
 * presence vs authority).
 */
export const DISCRETE_VIEWER_COMMANDS = new Set([
  "SetMode",
  "SetMuteSolo",
  "SetSelection",
  "ClearRegion",
]);

export function sessionRole(state: SessionState): string | null | undefined {
  return state.last_role ?? state.origin;
}

export function sessionSeq(state: SessionState): number {
  return state.server_seq;
}

export function sessionClientId(state: SessionState): string | null {
  const id = (state as { last_client_id?: string | null }).last_client_id;
  return id ?? null;
}

/** Keep the command ID paired with the newest observed server sequence. */
export function advanceCursorIfNewer(
  cursor: AppliedCursor,
  state: SessionState,
): AppliedCursor {
  const serverSeq = sessionSeq(state);
  if (serverSeq <= cursor.serverSeq) {
    return cursor;
  }
  return {
    serverSeq,
    commandId: state.last_command_id ?? cursor.commandId,
  };
}

/**
 * True when a meta poll's server_seq is no newer than the applied cursor, so the
 * caller can skip the GET /api/session/state round trip (#662).
 * Session twin of `pollSnapshotAlreadyApplied` in `document/cursor.ts`; keep the
 * two in step. Unlike it, a missing or 0 `server_seq` never skips here (the
 * session plane has no file-identity check to fall back on).
 */
export function sessionPollAlreadyApplied(
  metaSeq: number | undefined,
  cursor: AppliedCursor,
): boolean {
  return metaSeq !== undefined && metaSeq > 0 && metaSeq <= cursor.serverSeq;
}

/**
 * First WebSocket Snapshot: apply agent transport before marking command_id
 * applied (otherwise dedupe would no-op the in-flight agent play). An audition
 * only shows its range: it was for the page as it was then, so a reload doesn't
 * play it, or solo its track, again.
 */
export function baselineFromSnapshot(
  snap: SessionState,
  cursor: AppliedCursor,
): { apply: boolean; next: AppliedCursor; state: SessionState } {
  if (cursor.serverSeq !== 0) {
    return { apply: false, next: cursor, state: snap };
  }
  const seq = sessionSeq(snap);
  const role = sessionRole(snap);
  return {
    apply: role === "agent",
    next: { serverSeq: seq, commandId: snap.last_command_id },
    state: snap.agent_audition ? { ...snap, is_playing: false } : snap,
  };
}

function advance(cursor: AppliedCursor, state: SessionState): AppliedCursor {
  return {
    serverSeq: Math.max(sessionSeq(state), cursor.serverSeq),
    commandId: state.last_command_id ?? cursor.commandId,
  };
}

/**
 * Whether an Applied / polled snapshot should update the local DAW.
 *
 * Authority model (Figma-like):
 * - Agent commands apply (remote transport control).
 * - Own client echoes never apply (ack cursor only).
 * - Other viewers: selection/mode/mute may apply; SetPlaying / SetPlayhead do not.
 * - Playhead heartbeats never re-seek local audio.
 */
export function shouldApplyRemote(
  state: SessionState,
  cursor: AppliedCursor,
  opts: {
    commandType?: string | null;
    localPlaying?: boolean;
    localClientId?: string | null;
    commandClientId?: string | null;
  } = {},
): { apply: boolean; next: AppliedCursor } {
  const seq = sessionSeq(state);
  const cmd = state.last_command_id;
  if (seq && seq < cursor.serverSeq) {
    return { apply: false, next: cursor };
  }
  if (cmd && cmd === cursor.commandId) {
    return { apply: false, next: cursor };
  }
  if (seq && seq <= cursor.serverSeq && !cmd) {
    return { apply: false, next: cursor };
  }

  const author = opts.commandClientId ?? sessionClientId(state) ?? null;
  if (opts.localClientId && author && author === opts.localClientId) {
    return { apply: false, next: advance(cursor, state) };
  }

  const role = sessionRole(state);
  if (role === "agent") {
    return { apply: true, next: advance(cursor, state) };
  }

  const ctype = opts.commandType;
  if (
    ctype === "SetPlayhead" ||
    ctype === "SetPlaying" ||
    ctype === "SetRegion" ||
    ctype === "PresenceHeartbeat" ||
    ctype === "Ack" ||
    ctype === "AuditionInViewer" ||
    ctype === "PlayOsAudio"
  ) {
    // Viewer transport is local; agent-only types above already returned.
    return { apply: false, next: advance(cursor, state) };
  }
  if (ctype && DISCRETE_VIEWER_COMMANDS.has(ctype)) {
    return { apply: true, next: advance(cursor, state) };
  }

  // Polled snapshots: never stomp local transport while playing.
  if (opts.localPlaying) {
    return { apply: false, next: advance(cursor, state) };
  }

  if (seq > cursor.serverSeq) {
    // Paused: allow non-transport field refresh, but not is_playing flips from
    // anonymous polls — applyAgentSession must treat viewer polls carefully.
    return { apply: true, next: advance(cursor, state) };
  }
  return { apply: false, next: cursor };
}

/** Filter for WS Applied/Echo messages after the first Snapshot baseline. */
export function shouldHandleWsMessage(
  msg: {
    type: string;
    command?: { role?: string; type?: string; client_id?: string };
    snapshot: SessionState;
  },
  cursor: AppliedCursor,
  opts: { localPlaying?: boolean; localClientId?: string | null } = {},
): boolean {
  const snap = msg.snapshot;
  const author = msg.command?.client_id ?? sessionClientId(snap);
  if (opts.localClientId && author && author === opts.localClientId) {
    return false;
  }
  const role = msg.command?.role ?? sessionRole(snap);
  if (role === "agent" || snap.origin === "agent") {
    return true;
  }
  const ctype = msg.command?.type;
  if (
    ctype === "SetPlayhead" ||
    ctype === "SetPlaying" ||
    ctype === "SetRegion" ||
    ctype === "PresenceHeartbeat" ||
    ctype === "Ack"
  ) {
    return false;
  }
  if (ctype && DISCRETE_VIEWER_COMMANDS.has(ctype)) {
    return sessionSeq(snap) > cursor.serverSeq;
  }
  if (opts.localPlaying) {
    return false;
  }
  return sessionSeq(snap) > cursor.serverSeq;
}
