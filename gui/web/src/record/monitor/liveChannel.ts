/**
 * The browser's side of the room's media server requests (#6557).
 *
 * With a media server, every live track goes through it and the host makes
 * each call for this browser: a `Live` command on the record socket, answered
 * by an `Echo` whose `command_type` is `Live`. Each request carries a
 * `request_id` the host echoes back, so several can be in flight, and the
 * channel's `peer`, so a monitor restarted on the same socket gets a fresh
 * media server session rather than the one its old connection held. A refusal
 * comes back as the request's own reply with an `error`, never as a stray
 * frame. A refusal the room sends before the request reaches live media (a
 * rate limit, or not joined yet) is an `Error` frame that names the command
 * and the `request_id`, and fails that request at once too. `LiveTracks`
 * events say when someone's published tracks change.
 */

export type LiveOp = "publish" | "pull" | "answer" | "layer" | "close" | "list";

export type LiveTrack = {
  mid: string;
  name: string;
  participant_id?: string;
};

export type LiveReply = {
  type: "Echo";
  command_type: "Live";
  participant_id?: string;
  op?: LiveOp;
  request_id?: string;
  error?: { code: string; detail: string };
  sdp_type?: "offer" | "answer";
  sdp?: string;
  renegotiate?: boolean;
  tracks?: LiveTrack[];
  published?: Record<string, LiveRevisions>;
};

export type LiveRevisions = Record<string, number>;

/** The room's `Error` frame for one `Live` request it refused unrun. */
export type LiveRefusal = {
  type: "Error";
  command_type: "Live";
  request_id: string;
  code: string;
  detail?: string;
};

export type LiveTracksEvent = {
  type: "LiveTracks";
  plane?: "record";
  participant_id: string;
  tracks: LiveRevisions;
};

/** A request the host or the media server refused; `code` names why. */
export class LiveRequestError extends Error {
  readonly code: string;

  constructor(code: string, detail: string) {
    super(detail);
    this.name = "LiveRequestError";
    this.code = code;
  }
}

/** The host never answered (the socket dropped or the reply was lost). */
export const LIVE_TIMEOUT_CODE = "live_request_timeout";
/** The channel closed while the request waited. */
export const LIVE_CLOSED_CODE = "live_channel_closed";
const DEFAULT_TIMEOUT_MS = 15_000;
const REFUSED_DETAIL = "The host refused the live media request.";

export function isLiveReply(msg: unknown): msg is LiveReply {
  if (!msg || typeof msg !== "object") return false;
  const row = msg as Record<string, unknown>;
  return row.type === "Echo" && row.command_type === "Live";
}

export function isLiveRefusal(msg: unknown): msg is LiveRefusal {
  if (!msg || typeof msg !== "object") return false;
  const row = msg as Record<string, unknown>;
  return (
    row.type === "Error" &&
    row.command_type === "Live" &&
    typeof row.request_id === "string" &&
    typeof row.code === "string"
  );
}

export function isLiveTracks(msg: unknown): msg is LiveTracksEvent {
  if (!msg || typeof msg !== "object") return false;
  const row = msg as Record<string, unknown>;
  return (
    row.type === "LiveTracks" &&
    typeof row.participant_id === "string" &&
    !!row.tracks &&
    typeof row.tracks === "object" &&
    !Array.isArray(row.tracks) &&
    Object.values(row.tracks).every((revision) => typeof revision === "number")
  );
}

type Pending = {
  resolve: (reply: LiveReply) => void;
  reject: (err: LiveRequestError) => void;
  timer: ReturnType<typeof setTimeout>;
};

export type LiveChannelOpts = {
  /** Sends one `Live` command's payload on the record socket. */
  send: (payload: Record<string, unknown>) => void;
  timeoutMs?: number;
  /** Test seam for request ids. */
  nextId?: () => string;
  /** Names this media connection to the host; a new channel gets a new one. */
  peer?: string;
};

function newPeerId(): string {
  const bytes = new Uint8Array(8);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export class LiveChannel {
  private readonly send: (payload: Record<string, unknown>) => void;
  private readonly timeoutMs: number;
  private readonly nextId: () => string;
  private readonly peer: string;
  private readonly pending = new Map<string, Pending>();
  private counter = 0;
  private closed = false;

  constructor(opts: LiveChannelOpts) {
    this.send = opts.send;
    this.timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.peer = opts.peer ?? newPeerId();
    this.nextId =
      opts.nextId ??
      (() => {
        this.counter += 1;
        return `l${this.counter.toString(36)}`;
      });
  }

  /** Sends one request and resolves with its reply, or rejects with why not. */
  request(
    op: LiveOp,
    fields: Record<string, unknown> = {},
  ): Promise<LiveReply> {
    if (this.closed) {
      return Promise.reject(
        new LiveRequestError(LIVE_CLOSED_CODE, "Live media stopped."),
      );
    }
    const requestId = this.nextId();
    return new Promise<LiveReply>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(requestId);
        reject(
          new LiveRequestError(
            LIVE_TIMEOUT_CODE,
            "The host didn't answer in time.",
          ),
        );
      }, this.timeoutMs);
      this.pending.set(requestId, { resolve, reject, timer });
      try {
        this.send({ ...fields, op, request_id: requestId, peer: this.peer });
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(requestId);
        reject(
          new LiveRequestError(
            LIVE_CLOSED_CODE,
            err instanceof Error ? err.message : "Live media stopped.",
          ),
        );
      }
    });
  }

  /** Settles the request a reply or refusal answers; `false` for any other frame. */
  handleFrame(msg: unknown): boolean {
    const refused = isLiveRefusal(msg);
    if (!refused && (!isLiveReply(msg) || typeof msg.request_id !== "string")) {
      return false;
    }
    const requestId = msg.request_id as string;
    const waiting = this.pending.get(requestId);
    if (!waiting) return false;
    this.pending.delete(requestId);
    clearTimeout(waiting.timer);
    if (refused) {
      waiting.reject(
        new LiveRequestError(msg.code, msg.detail ?? REFUSED_DETAIL),
      );
    } else if (msg.error) {
      waiting.reject(new LiveRequestError(msg.error.code, msg.error.detail));
    } else {
      waiting.resolve(msg);
    }
    return true;
  }

  get waiting(): number {
    return this.pending.size;
  }

  dispose(): void {
    if (this.closed) return;
    this.closed = true;
    for (const [id, waiting] of this.pending) {
      clearTimeout(waiting.timer);
      waiting.reject(
        new LiveRequestError(LIVE_CLOSED_CODE, "Live media stopped."),
      );
      this.pending.delete(id);
    }
  }
}
