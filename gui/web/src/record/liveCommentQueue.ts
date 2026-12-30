import { randomUuid } from "../utils/randomUuid";
import { getTab, setTab } from "../utils/tabStorage";
export const MARKER_BODY = "Marker";
export const HOST_COMMENT_QUEUE_TOKEN = "host";
export const LIVE_COMMENT_QUEUE_MAX = 500;
export const LIVE_COMMENT_ID_PREFIX = "live-";

export type LiveCommentVisibility = "everyone" | "hosts";

export type LiveComment = {
  id: string;
  take_index: number;
  recording_ms: number;
  /** In the queue, by this device's clock; in the room's snapshot, by the room's. */
  pressed_wall_ms: number;
  author: string;
  body: string;
  visibility?: LiveCommentVisibility | null;
};

export function commentsQueueKey(token: string): string {
  return `record:${token}:comments`;
}

function newCommentId(): string {
  return `${LIVE_COMMENT_ID_PREFIX}${randomUuid()}`;
}

export function buildLiveComment(opts: {
  body: string;
  takeIndex: number;
  recordingMs: number;
  author: string;
  pressedWallMs?: number;
  id?: string;
  visibility?: LiveCommentVisibility;
}): LiveComment {
  const body = opts.body.trim() || MARKER_BODY;
  const comment: LiveComment = {
    id: opts.id || newCommentId(),
    take_index: opts.takeIndex,
    recording_ms: Math.max(0, Math.round(opts.recordingMs)),
    pressed_wall_ms: opts.pressedWallMs ?? Date.now(),
    author: opts.author,
    body,
  };
  if (opts.visibility !== undefined && body !== MARKER_BODY) {
    comment.visibility = opts.visibility;
  }
  return comment;
}

function mergeById(rows: LiveComment[]): LiveComment[] {
  const byId = new Map<string, LiveComment>();
  for (const row of rows) {
    byId.set(row.id, row);
  }
  return [...byId.values()];
}

function capQueue(rows: LiveComment[]): LiveComment[] {
  if (rows.length <= LIVE_COMMENT_QUEUE_MAX) {
    return rows;
  }
  return rows.slice(rows.length - LIVE_COMMENT_QUEUE_MAX);
}

export function loadCommentQueue(token: string): LiveComment[] {
  try {
    const raw = getTab(commentsQueueKey(token));
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) {
      return [];
    }
    return mergeById(
      parsed.filter((row): row is LiveComment => {
        return (
          !!row &&
          typeof row === "object" &&
          typeof (row as LiveComment).id === "string" &&
          typeof (row as LiveComment).body === "string"
        );
      }),
    );
  } catch {
    return [];
  }
}

export function saveCommentQueue(token: string, rows: LiveComment[]): boolean {
  try {
    return setTab(
      commentsQueueKey(token),
      JSON.stringify(capQueue(mergeById(rows))),
    );
  } catch {
    return false;
  }
}

export function enqueueComment(token: string, comment: LiveComment): boolean {
  const latest = loadCommentQueue(token);
  const byId = new Map(latest.map((row) => [row.id, row]));
  byId.set(comment.id, comment);
  return saveCommentQueue(token, [...byId.values()]);
}

export function dequeueComment(token: string, id: string): boolean {
  return saveCommentQueue(
    token,
    loadCommentQueue(token).filter((row) => row.id !== id),
  );
}

export function retainUnackedComments(
  token: string,
  ackedIds: ReadonlySet<string>,
): LiveComment[] {
  const latest = loadCommentQueue(token);
  const remaining = latest.filter((row) => !ackedIds.has(row.id));
  if (remaining.length !== latest.length) {
    saveCommentQueue(token, remaining);
  }
  return remaining;
}

/**
 * What the host is sent for a note: how long ago it was pressed instead of when, since this
 * device's clock can be wrong. Worked out again for each send.
 */
export function commentPayload(comment: LiveComment): Record<string, unknown> {
  const { pressed_wall_ms, ...rest } = comment;
  return { ...rest, pressed_ago_ms: Math.max(0, Date.now() - pressed_wall_ms) };
}

export function postLiveComment(
  send: (
    commandType: string,
    payload: Record<string, unknown>,
    commandId?: string,
  ) => boolean | void,
  token: string,
  opts: {
    body: string;
    takeIndex: number;
    recordingMs: number;
    author: string;
    visibility?: LiveCommentVisibility;
  },
): LiveComment | null {
  const comment = buildLiveComment(opts);
  const queued = enqueueComment(token, comment);
  const sent = send("Comment", commentPayload(comment));
  return queued || sent !== false ? comment : null;
}

export function liveTakeOpen(state: string | undefined): boolean {
  return state === "recording" || state === "paused";
}

export const COMMENTS_CLOSED_REASON =
  "You can comment while a take is running.";
export const COMMENTS_NOT_IN_ROOM_REASON =
  "You can comment once you're in the room.";
