/**
 * The host's side of the direct video path (#6041): answers each recorded
 * guest's offer with a connection of its own, holds at most one part of theirs
 * in memory, opens it with the room's key and puts it into this computer's
 * server, which made the ticket the part came with and checks it.
 */
import { ApiError } from "../../utils/apiError";
import type { DirectVideoKeys } from "../e2ee/directVideoKeys";
import { EarlySignals } from "../monitor/earlySignals";
import { HOST_ID } from "../monitor/liveKeys";
import type { RecordSignal } from "../monitor/signalBus";
import { type VideoArrival, VideoArrivals } from "./arrivals";
import {
  DirectVideoLink,
  type LinkSignals,
  pathOf,
  type VideoPath,
} from "./link";
import {
  GUARD_EVERY_BYTES,
  isChunkSize,
  KEY_UNKNOWN,
  NOT_DIRECT,
  openPart,
  PART_UNREADABLE,
  type PartFrame,
  type VideoFrame,
} from "./wire";

const STORE_ERROR = "video_store_error";
const DISK_FULL = "disk_full";
/** A full disk is tried again with one whole part this often, by one guest. */
export const DISK_FULL_MS = 2 * 60_000;
const SIGNALS_HELD_PER_GUEST = 64;

export type DirectVideoReceiverDeps = LinkSignals & {
  readonly keys: Pick<DirectVideoKeys, "keyOf" | "newestEpoch">;
  /** Puts an opened part into this computer's server; throws its refusal. */
  readonly store: (
    ticket: string,
    bytes: Uint8Array<ArrayBuffer>,
    signal: AbortSignal,
  ) => Promise<void>;
  readonly onArrivals: (arrivals: readonly VideoArrival[]) => void;
};

type Incoming = {
  readonly frame: PartFrame;
  /** Asked for as the part starts, so a key change on its way doesn't lose it. */
  readonly key: Promise<CryptoKey | null>;
  /** Let go of once it is opened, so only the opened part waits for the server. */
  sealed: Uint8Array<ArrayBuffer> | null;
  readonly over: AbortController;
  at: number;
  checkAt: number;
  path: Promise<VideoPath>;
};

const refusalFor = (path: VideoPath): string =>
  path === "relay" ? NOT_DIRECT : STORE_ERROR;

type Guest = { readonly link: DirectVideoLink; incoming: Incoming | null };

export class DirectVideoReceiver {
  private readonly deps: DirectVideoReceiverDeps;
  private readonly guests = new Map<string, Guest>();
  private readonly arrivals: VideoArrivals;
  private allowed: ReadonlySet<string> = new Set();
  /** Offers that wait until this page has the room's key. */
  private readonly held = new EarlySignals(SIGNALS_HELD_PER_GUEST);
  /** The newest key a guest sealed under that this page didn't have. */
  private readonly unknownEpochs = new Map<string, number>();
  private diskFullUntil = 0;

  constructor(deps: DirectVideoReceiverDeps) {
    this.deps = deps;
    this.arrivals = new VideoArrivals(deps.onArrivals);
  }

  /** The recorded guests of the room; anyone else's connection ends. */
  syncGuests(ids: readonly string[]): void {
    this.allowed = new Set(ids);
    for (const id of [...this.guests.keys()]) {
      if (!this.allowed.has(id)) this.drop(id);
    }
    this.arrivals.keep(this.allowed);
  }

  /** Their pages have told the room that nothing of the takes the host kept is left to send. */
  nothingLeft(ids: readonly string[]): void {
    for (const id of ids) this.arrivals.ended(id);
  }

  handleSignal(msg: RecordSignal): void {
    const id = msg.from;
    if (msg.to !== HOST_ID || !this.allowed.has(id)) return;
    const { connection_id: connectionId } = msg;
    const offers = msg.description?.type === "offer" && connectionId;
    // Each offer is for a new connection; the last one is over.
    if (offers) this.drop(id);
    if (!this.guests.has(id) && !this.hasRoomKey(id)) {
      this.held.hold(msg);
      return;
    }
    if (offers) {
      this.held.drop(id);
      this.guests.set(id, this.open(id, connectionId));
    }
    void this.guests.get(id)?.link.handleSignal(msg);
  }

  /** Answers the offers that waited for a key this page has now. */
  keysChanged(): void {
    for (const id of this.allowed) {
      if (!this.hasRoomKey(id)) continue;
      for (const msg of this.held.take(id)) this.handleSignal(msg);
    }
  }

  close(): void {
    this.syncGuests([]);
    this.held.clear();
    this.unknownEpochs.clear();
  }

  /**
   * Whether this page is the one to answer a guest: not before it has a room
   * key, and not while they seal under a newer one than it knows, as with a
   * second Record page of the same room. The page that has it answers.
   */
  private hasRoomKey(id: string): boolean {
    return this.deps.keys.newestEpoch() !== null && !this.isPastRoomKey(id);
  }

  private isPastRoomKey(id: string): boolean {
    const newest = this.deps.keys.newestEpoch();
    return newest !== null && newest < (this.unknownEpochs.get(id) ?? 0);
  }

  private drop(id: string): void {
    const guest = this.guests.get(id);
    if (!guest) return;
    this.guests.delete(id);
    this.abandon(id, guest);
    guest.link.close();
  }

  private open(id: string, connectionId: string): Guest {
    const guest: Guest = {
      link: new DirectVideoLink(id, connectionId, this.deps, {
        onFrame: (frame) => this.hear(id, guest, frame),
        onData: (data) => this.take(id, guest, data),
        onLost: () => {
          this.abandon(id, guest);
          if (this.guests.get(id) === guest) this.guests.delete(id);
        },
      }),
      incoming: null,
    };
    return guest;
  }

  private hear(id: string, guest: Guest, frame: VideoFrame): void {
    if (frame.t === "part") {
      this.begin(id, guest, frame);
    } else if (frame.t === "paused") {
      this.pause(id, guest, frame.id);
    }
  }

  /** The guest left a part on purpose. One that is here whole is still stored. */
  private pause(id: string, guest: Guest, partId: number): void {
    const { incoming } = guest;
    if (incoming?.frame.id !== partId) return;
    if (incoming.at === incoming.frame.bytes) return;
    incoming.over.abort();
    guest.incoming = null;
    this.arrivals.paused(id);
  }

  /** The part on its way won't come to its end on this connection. */
  private abandon(id: string, guest: Guest): void {
    if (!guest.incoming) return;
    guest.incoming.over.abort();
    guest.incoming = null;
    this.arrivals.broke(id, false);
  }

  /** A new part; one still on its way was given up by the guest. */
  private begin(id: string, guest: Guest, frame: PartFrame): void {
    guest.incoming?.over.abort();
    guest.incoming = null;
    const fullForMs = this.diskFullUntil - performance.now();
    if (fullForMs > 0) {
      this.arrivals.broke(id, true);
      this.sayRefused(guest, frame, DISK_FULL, fullForMs);
      return;
    }
    // This part finds out whether there is room again; the others wait for it.
    if (this.diskFullUntil > 0) this.markDiskFull();
    const incoming: Incoming = {
      frame,
      key: this.deps.keys.keyOf(id, frame.epoch),
      sealed: new Uint8Array(frame.bytes),
      over: new AbortController(),
      at: 0,
      checkAt: GUARD_EVERY_BYTES,
      path: pathOf(guest.link),
    };
    guest.incoming = incoming;
    void incoming.key.then((key) => {
      if (guest.incoming !== incoming) return;
      if (key) {
        this.arrivals.began(id);
        return;
      }
      this.unknownEpochs.set(id, frame.epoch);
      this.refuse(id, guest, incoming, KEY_UNKNOWN);
      // Their video goes to the other page, which tells the host about it.
      if (this.isPastRoomKey(id)) this.arrivals.forget(id);
    });
    this.watchPath(id, guest, incoming);
  }

  private take(id: string, guest: Guest, data: ArrayBuffer): void {
    const { incoming } = guest;
    // The rest of a part that was refused, still in the pipe.
    if (!incoming) return;
    const end = incoming.at + data.byteLength;
    if (
      !incoming.sealed ||
      !isChunkSize(data.byteLength) ||
      end > incoming.frame.bytes
    ) {
      this.drop(id);
      return;
    }
    incoming.sealed.set(new Uint8Array(data), incoming.at);
    incoming.at = end;
    if (end === incoming.frame.bytes) {
      void this.store(id, guest, incoming);
    } else if (end >= incoming.checkAt) {
      incoming.checkAt = end + GUARD_EVERY_BYTES;
      const before = incoming.path;
      incoming.path = pathOf(guest.link).then(async (path) => {
        const last = await before;
        return last === "direct" ? path : last;
      });
      this.watchPath(id, guest, incoming);
    }
  }

  private watchPath(id: string, guest: Guest, incoming: Incoming): void {
    void incoming.path.then((path) => {
      if (path !== "direct") {
        this.refuse(id, guest, incoming, refusalFor(path));
      }
    });
  }

  private async store(
    id: string,
    guest: Guest,
    incoming: Incoming,
  ): Promise<void> {
    const { frame, over } = incoming;
    let path = await incoming.path;
    // Looked at once more, so the last bytes are covered too.
    if (path === "direct") path = await pathOf(guest.link);
    if (path !== "direct") {
      this.refuse(id, guest, incoming, refusalFor(path));
      return;
    }
    const plain = await this.unseal(incoming);
    if (!plain) {
      this.refuse(id, guest, incoming, PART_UNREADABLE);
      return;
    }
    try {
      await this.deps.store(frame.ticket, plain, over.signal);
    } catch (error) {
      const refusal = error instanceof ApiError ? error : null;
      const { code = null, retryAfterSec = null } = refusal ?? {};
      this.refuse(
        id,
        guest,
        incoming,
        code ?? STORE_ERROR,
        retryAfterSec === null ? null : retryAfterSec * 1000,
      );
      return;
    }
    if (over.signal.aborted) return;
    guest.incoming = null;
    this.diskFullUntil = 0;
    this.arrivals.stored(id, plain.byteLength);
    guest.link.say({ t: "stored", id: frame.id });
  }

  /** Without a key the part was refused as it began, and this says nothing more. */
  private async unseal(
    incoming: Incoming,
  ): Promise<Uint8Array<ArrayBuffer> | null> {
    const key = await incoming.key;
    const plain =
      key && incoming.sealed
        ? await openPart(key, incoming.frame, incoming.sealed)
        : null;
    incoming.sealed = null;
    return plain;
  }

  private markDiskFull(): void {
    this.diskFullUntil = performance.now() + DISK_FULL_MS;
  }

  private refuse(
    id: string,
    guest: Guest,
    incoming: Incoming,
    code: string,
    retryAfterMs: number | null = null,
  ): void {
    if (guest.incoming !== incoming) return;
    incoming.over.abort();
    guest.incoming = null;
    if (code === DISK_FULL) this.markDiskFull();
    if (code === "take_discarded") this.arrivals.ended(id);
    else this.arrivals.broke(id, code === DISK_FULL);
    this.sayRefused(
      guest,
      incoming.frame,
      code,
      code === DISK_FULL ? DISK_FULL_MS : retryAfterMs,
    );
  }

  private sayRefused(
    { link }: Guest,
    { id }: PartFrame,
    code: string,
    retryAfterMs: number | null,
  ): void {
    link.say({
      t: "refused",
      id,
      code,
      ...(retryAfterMs === null
        ? {}
        : { retry_after_ms: Math.ceil(retryAfterMs) }),
    });
  }
}
