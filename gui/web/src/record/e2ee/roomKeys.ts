import { checkEpoch, newRoomKey } from "./frameCrypto";
import {
  EXCHANGE_KEY_CHARS,
  type ExchangeKeys,
  generateExchangeKeys,
  type HostIdentity,
  isExchangeKey,
  proveExchangeKey,
  type SealTrust,
  unwrapRoomKey,
  verifyExchangeKey,
  type WrappedRoomKey,
  wrapRoomKey,
} from "./roomKeyWrap";

/**
 * Who holds which room key, and when it changes (#6557, docs/record-sfu.md
 * "Privacy"). The host makes the room keys in one place and seals each for
 * every person who proves their exchange key with the link secret; a person
 * opens only seals the host the link names has signed. Keys go by whatever
 * carries messages between the host and each person (the record WebSocket);
 * these classes only make and read the messages.
 *
 * A new key is read by everyone before anyone sends under it: each browser adds
 * it for reading, switches its senders after `SWITCH_DELAY_MS`, and drops the
 * old key `OLD_KEY_GRACE_MS` after that, so nobody hears a gap. Someone leaving
 * starts a new key, so they can't read what follows; rotations are spaced at
 * least `MIN_ROTATE_MS` apart, and leaves in between share one.
 */

export const SWITCH_DELAY_MS = 1_500;
export const OLD_KEY_GRACE_MS = 10_000;
export const MIN_ROTATE_MS = 2_000;

/** A person to the host: their exchange key and its proof. */
export type KeyHello = {
  readonly type: "E2eeHello";
  readonly public_key: string;
  readonly proof: string;
};

/** The host to one person: the room key sealed for them. */
export type KeySeal = {
  readonly type: "E2eeKey";
  readonly wrapped: WrappedRoomKey;
};

/** Where room keys go in this browser: `LiveE2ee` in the app. */
export type RoomKeySink = {
  addRoomKey(epoch: number, roomKey: Uint8Array): Promise<void>;
  setSendEpoch(epoch: number): Promise<void>;
  dropEpoch(epoch: number): Promise<void>;
};

/** Runs `fn` after `ms`; the return cancels it. */
export type Schedule = (fn: () => void, ms: number) => () => void;

const realSchedule: Schedule = (fn, ms) => {
  const id = setTimeout(fn, ms);
  return () => clearTimeout(id);
};

/** Switches a sink to a new key the way every browser in the room does. */
class KeySwitcher {
  private readonly sink: RoomKeySink;
  private readonly schedule: Schedule;
  private readonly onError: (err: unknown) => void;
  private sendEpoch: number | null = null;
  private readonly pending = new Set<() => void>();
  private stopped = false;
  private switching: Promise<void> = Promise.resolve();

  constructor(
    sink: RoomKeySink,
    schedule: Schedule,
    onError: (err: unknown) => void,
  ) {
    this.sink = sink;
    this.schedule = schedule;
    this.onError = onError;
  }

  /** Reads `epoch` now; sends under it at once if nothing was sent yet, else after the delay. */
  async add(epoch: number, roomKey: Uint8Array): Promise<void> {
    if (this.stopped) return;
    await this.sink.addRoomKey(epoch, roomKey);
    if (this.stopped) return;
    if (this.sendEpoch === null) {
      await this.switchTo(epoch);
      return;
    }
    this.later(SWITCH_DELAY_MS, () => this.switchTo(epoch));
  }

  stop(): void {
    this.stopped = true;
    for (const cancel of this.pending) cancel();
    this.pending.clear();
  }

  /** One switch at a time, so each reads the epoch the last one settled on. */
  private switchTo(epoch: number): Promise<void> {
    const next = this.switching.then(() => this.switchNow(epoch));
    this.switching = next.catch(() => undefined);
    return next;
  }

  private async switchNow(epoch: number): Promise<void> {
    if (this.stopped) return;
    const old = this.sendEpoch;
    if (old !== null && epoch <= old) return; // a later key already took over
    await this.sink.setSendEpoch(epoch);
    this.sendEpoch = epoch;
    if (old !== null) {
      this.later(OLD_KEY_GRACE_MS, () => this.sink.dropEpoch(old));
    }
  }

  private later(ms: number, step: () => Promise<void>): void {
    if (this.stopped) return;
    const cancel = this.schedule(() => {
      this.pending.delete(cancel);
      step().catch(this.onError);
    }, ms);
    this.pending.add(cancel);
  }
}

export type RoomKeyHostOpts = {
  roomId: string;
  identity: HostIdentity;
  /** From `linkAuthKey(linkSecret)`. */
  authKey: CryptoKey;
  /** The host's own browser. */
  sink: RoomKeySink;
  /** Sends a seal to one person. */
  sendTo: (participantId: string, msg: KeySeal) => void;
  onError?: (err: unknown) => void;
  /**
   * A person whose hello didn't check out: their link's keys are for another
   * copy of the room (copied in another browser, or before a reload whose keys
   * weren't kept). Theirs alone; never a failure of the host's room. Neither
   * this nor `onGoodHello` is told for a hello checked across a leave.
   */
  onBadHello?: (participantId: string) => void;
  /** A person whose hello checked out, so their link has this room's keys. */
  onGoodHello?: (participantId: string) => void;
  schedule?: Schedule;
  now?: () => number;
  /** The first key's epoch (default 1); later keys count up from it. */
  firstEpoch?: number;
  /** Told each epoch as the host makes its key, so a restart can go above it. */
  onEpoch?: (epoch: number) => void;
  /** Test seam: how a seal is made. */
  wrap?: typeof wrapRoomKey;
};

/** The host's side: makes room keys and seals them for each person. */
export class RoomKeyHost {
  private readonly opts: RoomKeyHostOpts;
  private readonly switcher: KeySwitcher;
  private readonly schedule: Schedule;
  private readonly now: () => number;
  private readonly onError: (err: unknown) => void;
  /** Each person's proven exchange key. */
  private readonly people = new Map<string, string>();
  /** Leaves per person, so a hello sent before a leave can't land after it. */
  private readonly leaves = new Map<string, number>();
  private epoch = 0;
  private roomKey: Uint8Array | null = null;
  private lastRotateAt = Number.NEGATIVE_INFINITY;
  private rotateDue: (() => void) | null = null;
  private stopped = false;
  /** One change at a time, so seals go out in epoch order. */
  private queue: Promise<void> = Promise.resolve();

  constructor(opts: RoomKeyHostOpts) {
    this.opts = opts;
    this.schedule = opts.schedule ?? realSchedule;
    this.now = opts.now ?? Date.now;
    this.onError = opts.onError ?? (() => undefined);
    this.switcher = new KeySwitcher(opts.sink, this.schedule, this.onError);
    const first = opts.firstEpoch ?? 1;
    checkEpoch(first);
    this.epoch = first - 1;
  }

  /** The current epoch, one below `firstEpoch` before `start`. */
  get currentEpoch(): number {
    return this.epoch;
  }

  /** Makes the first room key; rejects if it couldn't be made. */
  start(): Promise<void> {
    const made = this.queue.then(() =>
      this.stopped ? undefined : this.newKey(),
    );
    this.queue = made.catch(this.onError);
    return made;
  }

  /** A person's hello: sealed the current key once their proof checks out. */
  onHello(participantId: string, msg: unknown): Promise<void> {
    const leftBefore = this.leaves.get(participantId) ?? 0;
    return this.run(async () => {
      const hello = parseHello(msg);
      if (!hello) return;
      const ctx = { roomId: this.opts.roomId, participantId };
      const ok = await verifyExchangeKey(
        hello.public_key,
        hello.proof,
        ctx,
        this.opts.authKey,
      );
      const good = ok && (await isExchangeKey(hello.public_key));
      // They left while this was checked: only a later hello brings them back.
      const leftSince = (this.leaves.get(participantId) ?? 0) !== leftBefore;
      if (this.stopped || leftSince) return;
      if (!good) {
        this.opts.onBadHello?.(participantId);
        return;
      }
      this.opts.onGoodHello?.(participantId);
      this.people.set(participantId, hello.public_key);
      if (this.roomKey) await this.seal(participantId, hello.public_key);
    });
  }

  /** Someone left: a new key soon, so they can't read what follows. */
  onLeave(participantId: string): void {
    if (this.stopped) return;
    this.leaves.set(participantId, (this.leaves.get(participantId) ?? 0) + 1);
    if (!this.people.delete(participantId)) return;
    if (this.rotateDue) return; // one rotation covers every leave until it runs
    const wait = Math.max(0, this.lastRotateAt + MIN_ROTATE_MS - this.now());
    this.rotateDue = this.schedule(() => {
      void this.run(() => {
        // Leaves until now are covered by this rotation's list of people.
        this.rotateDue = null;
        return this.newKey();
      });
    }, wait);
  }

  stop(): void {
    this.stopped = true;
    this.rotateDue?.();
    this.rotateDue = null;
    this.switcher.stop();
    this.roomKey?.fill(0);
    this.roomKey = null;
    this.people.clear();
    this.leaves.clear();
  }

  private run(step: () => Promise<void>): Promise<void> {
    const next = this.queue.then(() => (this.stopped ? undefined : step()));
    this.queue = next.catch(this.onError);
    return this.queue;
  }

  private async newKey(): Promise<void> {
    this.epoch += 1;
    this.opts.onEpoch?.(this.epoch);
    this.lastRotateAt = this.now();
    this.roomKey?.fill(0);
    const roomKey = newRoomKey();
    this.roomKey = roomKey;
    // Everyone gets it before the host's own senders move to it. Someone whose
    // seal fails is dropped, never allowed to hold back the host's own switch.
    const people = [...this.people];
    const sealed = await Promise.allSettled(
      people.map(([id, pub]) => this.seal(id, pub)),
    );
    sealed.forEach((result, i) => {
      const id = people[i]?.[0];
      if (result.status === "rejected" && id !== undefined) {
        this.people.delete(id);
        this.onError(result.reason);
      }
    });
    if (this.stopped) return;
    await this.switcher.add(this.epoch, roomKey);
  }

  private async seal(participantId: string, publicKey: string): Promise<void> {
    if (!this.roomKey) return;
    // Its own copy: `stop` wipes the room key, and this must never seal zeros.
    const roomKey = new Uint8Array(this.roomKey);
    try {
      const wrapped = await (this.opts.wrap ?? wrapRoomKey)(
        roomKey,
        this.epoch,
        publicKey,
        { roomId: this.opts.roomId, participantId },
        this.opts.identity,
      );
      // Stopped, or they left (or came back with another key) while it was made.
      if (this.stopped || this.people.get(participantId) !== publicKey) return;
      this.opts.sendTo(participantId, { type: "E2eeKey", wrapped });
    } finally {
      roomKey.fill(0);
    }
  }
}

export type RoomKeyGuestOpts = {
  roomId: string;
  participantId: string;
  /** From the invite link's fragment. */
  hostFingerprint: string;
  /** From `linkAuthKey(linkSecret)`. */
  authKey: CryptoKey;
  sink: RoomKeySink;
  /** Sends a message to the host. */
  send: (msg: KeyHello) => void;
  onError?: (err: unknown) => void;
  schedule?: Schedule;
  /** Test seam: this browser's exchange keys. */
  exchangeKeys?: () => Promise<ExchangeKeys>;
};

/** A person's side: proves their exchange key and opens the host's seals. */
export class RoomKeyGuest {
  private readonly opts: RoomKeyGuestOpts;
  private readonly switcher: KeySwitcher;
  private readonly onError: (err: unknown) => void;
  private own: Promise<ExchangeKeys> | null = null;
  private latest: SealTrust["latest"] = null;
  private stopped = false;
  private queue: Promise<void> = Promise.resolve();

  constructor(opts: RoomKeyGuestOpts) {
    this.opts = opts;
    this.onError = opts.onError ?? (() => undefined);
    this.switcher = new KeySwitcher(
      opts.sink,
      opts.schedule ?? realSchedule,
      this.onError,
    );
  }

  /** The newest epoch opened, if any. */
  get epoch(): number | null {
    return this.latest?.epoch ?? null;
  }

  /** Sends the hello; again after a reconnect, with the same exchange key. */
  async hello(): Promise<void> {
    if (this.stopped) return;
    this.own ??= (this.opts.exchangeKeys ?? generateExchangeKeys)();
    const own = await this.own;
    const ctx = {
      roomId: this.opts.roomId,
      participantId: this.opts.participantId,
    };
    const proof = await proveExchangeKey(own.publicKey, ctx, this.opts.authKey);
    if (this.stopped) return;
    this.opts.send({ type: "E2eeHello", public_key: own.publicKey, proof });
  }

  /** A seal from the host; one that doesn't open is reported and ignored. */
  onKey(msg: unknown): Promise<void> {
    const next = this.queue.then(() => this.open(msg));
    this.queue = next.catch(this.onError);
    return this.queue;
  }

  stop(): void {
    this.stopped = true;
    this.switcher.stop();
  }

  private async open(msg: unknown): Promise<void> {
    if (this.stopped || !this.own) return;
    const wrapped = parseSeal(msg);
    if (!wrapped) return;
    const opened = await unwrapRoomKey(
      wrapped,
      await this.own,
      { roomId: this.opts.roomId, participantId: this.opts.participantId },
      { hostFingerprint: this.opts.hostFingerprint, latest: this.latest },
    );
    try {
      if (this.latest?.epoch === opened.epoch) return; // the same key again
      if (opened.roomKey.every((b) => b === 0)) {
        throw new Error("the host sealed an empty room key");
      }
      if (this.stopped) return;
      await this.switcher.add(opened.epoch, opened.roomKey);
      // Held only once the sink took it, so a resend can try again.
      this.latest = { epoch: opened.epoch, keyDigest: opened.keyDigest };
    } finally {
      opened.roomKey.fill(0);
    }
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null;
}

function parseHello(msg: unknown): KeyHello | null {
  if (!isRecord(msg) || msg.type !== "E2eeHello") return null;
  const { public_key, proof } = msg;
  if (typeof public_key !== "string" || typeof proof !== "string") return null;
  if (public_key.length !== EXCHANGE_KEY_CHARS || proof.length > 200)
    return null;
  return { type: "E2eeHello", public_key, proof };
}

/** A seal's fixed-size text fields: a P-256 point, the ML-KEM-768 ciphertext, the IV. */
const SEAL_EXACT = { ephemeral: 87, kem: 1451, iv: 16, host: 87 } as const;
/** Its other text fields, at most this long. */
const SEAL_MAX = { sealed: 400, signature: 400 } as const;

function parseSeal(msg: unknown): WrappedRoomKey | null {
  if (!isRecord(msg) || msg.type !== "E2eeKey" || !isRecord(msg.wrapped)) {
    return null;
  }
  const w = msg.wrapped;
  if (typeof w.epoch !== "number" || typeof w.keyId !== "number") return null;
  for (const [field, chars] of Object.entries(SEAL_EXACT)) {
    const v = w[field];
    if (typeof v !== "string" || v.length !== chars) return null;
  }
  for (const [field, chars] of Object.entries(SEAL_MAX)) {
    const v = w[field];
    if (typeof v !== "string" || v.length > chars) return null;
  }
  return {
    epoch: w.epoch,
    keyId: w.keyId,
    ephemeral: w.ephemeral as string,
    kem: w.kem as string,
    iv: w.iv as string,
    sealed: w.sealed as string,
    host: w.host as string,
    signature: w.signature as string,
  };
}
