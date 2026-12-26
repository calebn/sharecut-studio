/**
 * The guest's side of the direct video path (#6041): opens one connection to
 * the host's page when the first part is to go, sends sealed parts one at a
 * time, and lets go of it after a quiet minute. A dropped connection fails the
 * part in hand; the queue's next try opens a new one. Nothing is ever sent over
 * a relay, or unsealed.
 */
import { withAbortTimeout } from "../../utils/abortTimeout";
import { ApiError } from "../../utils/apiError";
import { randomUuid } from "../../utils/randomUuid";
import type { DirectVideoKeys } from "../e2ee/directVideoKeys";
import { sendGuardedDirectBytes } from "../keeper/directChannelSend";
import { HOST_ID } from "../monitor/liveKeys";
import { subscribeVideoSignal } from "../monitor/signalBus";
import {
  type DirectHoldReason,
  type SendVideoPart,
  VideoHeldError,
  VideoPartRefusedError,
} from "../upload/videoHttp";
import { DirectVideoLink, type LinkSignals, pathOf } from "./link";
import {
  KEY_UNKNOWN,
  NOT_DIRECT,
  PART_UNREADABLE,
  type RefusedFrame,
  sealPart,
  type VideoFrame,
} from "./wire";

export const CONNECT_MS = 20_000;
export const KEY_WAIT_MS = 15_000;
export const IDLE_MS = 60_000;
/** A key change can miss the host's page once; twice, and another page of the host's has the key. */
const KEY_MISSES = 2;

const REFUSED_STATUS: Readonly<Record<string, number>> = {
  take_discarded: 409,
  video_upload_gone: 409,
  disk_full: 507,
};

export type DirectVideoSenderDeps = LinkSignals & {
  /** This guest's participant id, once in the room. */
  readonly localId: () => string | null;
  readonly keys: Pick<DirectVideoKeys, "sendKey" | "sends">;
};

/** The host's page came into the room anew: an offer it never saw is made again. */
class OfferAgainError extends Error {}

/** `work`, or the reason of the first of `signals` to abort. */
function orAbort<T>(work: Promise<T>, signals: AbortSignal[]): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const stop = () => {
      reject(signals.find((signal) => signal.aborted)?.reason as Error);
    };
    const settle = () => {
      for (const signal of signals) signal.removeEventListener("abort", stop);
    };
    for (const signal of signals) signal.addEventListener("abort", stop);
    if (signals.some((signal) => signal.aborted)) stop();
    work.then(resolve, reject).finally(settle);
  });
}

function refusalOf({ code, retry_after_ms }: RefusedFrame): Error {
  if (code === NOT_DIRECT) return new VideoHeldError("no_direct");
  if (code === KEY_UNKNOWN) {
    return new Error("The host doesn't hold this room key yet");
  }
  if (code === PART_UNREADABLE || code === "video_ticket_invalid") {
    return new VideoPartRefusedError(400);
  }
  return new ApiError(
    "The host couldn't store this video part",
    code,
    REFUSED_STATUS[code] ?? 503,
    null,
    null,
    retry_after_ms === undefined ? null : Math.ceil(retry_after_ms / 1000),
  );
}

/** One connection to the host's page, from its offer until it is over. */
class Connection {
  readonly link: DirectVideoLink;
  /** Resolves once the channel is open on a direct path. */
  readonly ready: Promise<void>;
  opened = false;
  onAnswer: ((frame: VideoFrame) => void) | null = null;
  private keyMisses = 0;
  private readonly over = new AbortController();
  private readonly timer: ReturnType<typeof setTimeout>;
  private readonly unsubscribe: () => void;
  private readonly onOver: () => void;

  constructor(
    deps: DirectVideoSenderDeps,
    localId: string,
    onOver: () => void,
  ) {
    this.onOver = onOver;
    let onOpen: () => void = () => undefined;
    const open = new Promise<void>((resolve) => {
      onOpen = resolve;
    });
    this.link = new DirectVideoLink(HOST_ID, randomUuid(), deps, {
      onOpen: () => {
        this.opened = true;
        clearTimeout(this.timer);
        onOpen();
      },
      onFrame: (frame) => this.hear(frame),
      onLost: () => this.end(this.why()),
    });
    this.timer = setTimeout(() => this.end(this.why()), CONNECT_MS);
    this.unsubscribe = subscribeVideoSignal((msg) => {
      if (msg.from === HOST_ID && msg.to === localId) {
        void this.link.handleSignal(msg);
      }
    });
    this.ready = open.then(async () => {
      const path = await pathOf(this.link);
      if (path === "direct") return;
      this.end(
        path === "relay"
          ? new VideoHeldError("no_direct")
          : new Error("The direct connection couldn't be checked"),
      );
    });
    this.link.offer().catch((error: Error) => this.end(error));
  }

  /** Aborted with the reason once this connection is over. */
  get gone(): AbortSignal {
    return this.over.signal;
  }

  end(reason: Error): void {
    if (this.gone.aborted) return;
    clearTimeout(this.timer);
    this.unsubscribe();
    this.onOver();
    this.link.close();
    this.over.abort(reason);
  }

  private hear(frame: VideoFrame): void {
    this.onAnswer?.(frame);
    if (frame.t === "stored") this.keyMisses = 0;
    if (frame.t !== "refused" || frame.code !== KEY_UNKNOWN) return;
    this.keyMisses += 1;
    if (this.keyMisses >= KEY_MISSES) this.end(refusalOf(frame));
  }

  private why(): Error {
    if (this.opened) {
      return new Error("The direct connection to the host dropped");
    }
    return new VideoHeldError(this.link.heard ? "no_direct" : "no_bucket");
  }
}

export class DirectVideoSender {
  private readonly deps: DirectVideoSenderDeps;
  private current: Connection | null = null;
  private idle: ReturnType<typeof setTimeout> | undefined;
  private nextId = 1;
  private waiting: DirectHoldReason | null = null;

  constructor(deps: DirectVideoSenderDeps) {
    this.deps = deps;
  }

  readonly sendPart: SendVideoPart = (ticket, bytes, timeoutMs, signal) =>
    withAbortTimeout(
      timeoutMs,
      "Sending this video part to the host took too long.",
      async (timed) => {
        const localId = this.deps.localId();
        if (!localId) throw new Error("Not in the room yet");
        clearTimeout(this.idle);
        this.waiting = null;
        try {
          await this.sendTo(localId, ticket, bytes, timed);
        } catch (error) {
          if (error instanceof VideoHeldError) {
            this.waiting = error.reason;
            if (error.reason === "no_direct") this.current?.end(error);
          }
          throw error;
        } finally {
          this.rest();
        }
      },
      signal,
    );

  /** What the last part waits for, when trying again at once would not help. */
  waitsFor(): DirectHoldReason | null {
    return this.waiting;
  }

  /** The host's page came into the room: one that was away saw no offer. */
  hostIsBack(): void {
    if (this.current && !this.current.opened) {
      this.current.end(new OfferAgainError());
    }
  }

  /** Lets go of the host's page until the next part. */
  close(): void {
    clearTimeout(this.idle);
    this.current?.end(
      new Error("The direct connection to the host was closed"),
    );
  }

  private rest(): void {
    clearTimeout(this.idle);
    this.idle = setTimeout(() => this.close(), IDLE_MS);
  }

  private async sendTo(
    localId: string,
    ticket: string,
    plain: Uint8Array,
    timed: AbortSignal,
  ): Promise<void> {
    // No connection is worth making before there is a key to seal with.
    if (!(await orAbort(this.deps.keys.sends(KEY_WAIT_MS), [timed]))) {
      throw new VideoHeldError("no_key");
    }
    for (;;) {
      this.current ??= new Connection(this.deps, localId, () => {
        this.current = null;
      });
      try {
        await this.deliver(this.current, localId, ticket, plain, timed);
        return;
      } catch (error) {
        if (!(error instanceof OfferAgainError)) throw error;
      }
    }
  }

  private async deliver(
    connection: Connection,
    localId: string,
    ticket: string,
    plain: Uint8Array,
    timed: AbortSignal,
  ): Promise<void> {
    const { link, gone } = connection;
    const ends = [timed, gone];
    await orAbort(connection.ready, ends);
    const sealing = await orAbort(this.deps.keys.sendKey(localId), ends);
    if (!sealing) throw new VideoHeldError("no_key");
    const id = this.nextId;
    this.nextId += 1;
    const { frame, sealed } = await sealPart(
      sealing.key,
      { id, ticket, epoch: sealing.epoch },
      plain,
    );
    timed.throwIfAborted();
    gone.throwIfAborted();
    const stop = new AbortController();
    const halt = () => stop.abort();
    for (const signal of ends) signal.addEventListener("abort", halt);
    const answered = new Promise<void>((resolve, reject) => {
      connection.onAnswer = (answer) => {
        if (answer.t === "stored" && answer.id === id) resolve();
        if (answer.t === "refused" && answer.id === id) {
          halt();
          reject(refusalOf(answer));
        }
      };
    });
    const outcome = orAbort(answered, ends);
    // Read below, after the bytes are out; a refusal can come before that.
    outcome.catch(() => undefined);
    try {
      const { channel } = link;
      if (!channel || !link.say(frame)) {
        connection.end(new Error("The direct connection to the host dropped"));
        return await outcome;
      }
      const sent = await sendGuardedDirectBytes({
        channel,
        peer: link.pc,
        bytes: sealed,
        signal: stop.signal,
      });
      if (!sent.ok && sent.reason !== "aborted") {
        connection.end(
          sent.guard?.reason === "relay_candidate"
            ? new VideoHeldError("no_direct")
            : new Error(sent.detail),
        );
      }
      await outcome;
    } finally {
      for (const signal of ends) signal.removeEventListener("abort", halt);
      connection.onAnswer = null;
      // Left on purpose, as for audio: the host's page has nothing to worry about.
      if (timed.aborted && (timed.reason as Error).name !== "TimeoutError") {
        link.say({ t: "paused", id });
      }
    }
  }
}
