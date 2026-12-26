/** An in-memory broker and bucket that obey docs/guest-inbox.md. */

import { sha256 } from "@noble/hashes/sha2.js";
import { pcmWavHeader } from "../../audio/wavHeader";
import {
  type AttemptRef,
  type Auth,
  decodeKeys,
  decodePresigned,
  decodeReply,
  decodeWithdraw,
  type InboxBroker,
  type KeysReply,
  type PresignedPut,
  type PutResult,
  type Reply,
  type Target,
  type Unanswered,
  type WithdrawReply,
} from "../../record/inbox/broker";
import {
  capTokenFor,
  headerHash,
  keyId,
  savedMacFor,
  takeRefFor,
} from "../../record/inbox/keys";
import type { Sealed } from "../../record/inbox/seal";
import {
  concatBytes,
  encodeHeader,
  type InboxHeader,
  parseHeader,
  partCount,
  ROOM_TONE_TAKE_INDEX,
  suiteOfPublicKey,
  toHex,
  wrapLen,
} from "../../record/inbox/wire";
import {
  apply,
  type BrokerEvent,
  CAPABILITY_TTL_MS,
  type CapabilityState,
  decideIntent,
  decidePresign,
  type Entitlement,
  type Envelope,
  type InboxCapability,
  newCapabilityState,
  type Revocation,
  renewCapability,
  requestComplete,
  settle,
  startEnvelope,
  stateView,
} from "./brokerRules";
import { openManifest, openPart, unwrapContentKey } from "./hostOpen";

type Registered = {
  cap: InboxCapability;
  state: CapabilityState;
  token: string;
  linkSecret: Uint8Array;
  /** The keys the key call hands out: the registered link's, until `offerKeys`. */
  keys: Uint8Array;
};

type Stored = {
  owner: Registered;
  raw: Uint8Array;
  header: InboxHeader;
  envelope: Envelope;
};

type Grant = {
  key: string;
  attempt: string;
  target: Target;
  sha: string;
  expiresMs: number;
};

export type LinkKeys = {
  capabilityId: Uint8Array;
  linkSecret: Uint8Array;
  inboxPk: Uint8Array;
  recoveryPk: Uint8Array;
  sessionId: string;
};

/** An unknown capability and a wrong token answer the same. */
export class UnauthorizedError extends Error {}
export class NotFoundError extends Error {}
export class BadRequestError extends Error {}

type Refusal = { reason: string; revocation: string | null };
type RawSnapshot = { attempt: string; state: unknown; next: unknown };
/** A reply as it goes over the wire, before the client has read it. */
export type RawReply =
  | { kind: "ok"; value: unknown; snapshot: RawSnapshot }
  | { kind: "refused"; refused: Refusal; snapshot: RawSnapshot }
  | Unanswered;

export class FakeBroker implements InboxBroker {
  offline = false;
  entitlement: Entitlement = { reason: "ok", capacity_bytes: 10 ** 12 };
  /** Answers the next presigns with this refusal reason. */
  presignRefusal: string | null = null;
  /** Makes every put answer this without storing. */
  putAnswer: PutResult | null = null;
  /** Hands out these bytes as a link's keys, as a lying broker would. */
  keysOverride: Uint8Array | null = null;
  /**
   * Answers the key call even while `offline`, as for a page that fetched a
   * link's keys before the broker went away. Tests of the key call turn it off.
   */
  keysWhileOffline = true;
  readonly log: { method: string; values: unknown[] }[] = [];
  readonly bucket = new Map<string, Uint8Array>();
  private readonly digests = new WeakMap<Uint8Array, string>();
  readonly envelopes = new Map<string, Stored>();
  private readonly capabilities = new Map<string, Registered>();
  private readonly grants = new Map<string, Grant>();

  private readonly now: () => number;

  constructor(now: () => number) {
    this.now = now;
  }

  register(link: LinkKeys, takes = 10): void {
    const id = toHex(link.capabilityId);
    const suite = suiteOfPublicKey(link.inboxPk);
    const takeRefs = [...Array(takes).keys(), ROOM_TONE_TAKE_INDEX].map(
      (take) => toHex(takeRefFor(link.linkSecret, link.sessionId, take)),
    );
    const keys = concatBytes(link.inboxPk, link.recoveryPk);
    this.capabilities.set(id, {
      linkSecret: link.linkSecret,
      keys,
      token: toHex(capTokenFor(link.linkSecret)),
      state: newCapabilityState(this.now() + CAPABILITY_TTL_MS),
      cap: {
        capability_id: id,
        workspace_ref: "ws_main",
        take_refs: takeRefs,
        max_segments_per_take: 8,
        max_bytes: 10 ** 10,
        inbox_key_id: toHex(keyId(link.inboxPk)),
        recovery_key_id: toHex(keyId(link.recoveryPk)),
        suite_id: suite,
      },
    });
  }

  /**
   * The key call hands out this link's keys from now on, as after a re-key,
   * while the capability's scope keeps the key ids it was registered with.
   */
  offerKeys(link: LinkKeys): void {
    this.owner(link.capabilityId).keys = concatBytes(
      link.inboxPk,
      link.recoveryPk,
    );
  }

  renew(capabilityId: Uint8Array): void {
    const found = this.owner(capabilityId);
    found.state = renewCapability(
      found.state,
      this.now(),
      this.now() + CAPABILITY_TTL_MS,
    );
  }

  expire(capabilityId: Uint8Array): void {
    const found = this.owner(capabilityId);
    found.state = { ...found.state, notAfterMs: this.now() };
  }

  setMaxBytes(capabilityId: Uint8Array, maxBytes: number): void {
    this.owner(capabilityId).cap.max_bytes = maxBytes;
  }

  revoke(capabilityId: Uint8Array, revocation: Revocation): void {
    const found = this.owner(capabilityId);
    found.state = {
      ...found.state,
      revocations: [...found.state.revocations, revocation],
    };
    for (const [attempt, stored] of this.envelopes) {
      if (stored.owner === found) {
        this.advance(attempt, { type: "revoked", ...revocation });
      }
    }
  }

  reservations(capabilityId: Uint8Array): number {
    return this.owner(capabilityId).state.reservations.size;
  }

  view(attempt: string) {
    const stored = this.envelopes.get(attempt);
    return stored ? stateView(stored.envelope) : null;
  }

  host(attempt: string, event: BrokerEvent): void {
    this.reconcile(attempt);
    this.advance(attempt, event);
  }

  /** The host lands the file and posts the proof only it can make. */
  land(attempt: string, fileSha256: Uint8Array): void {
    const stored = this.required(attempt);
    const mac = savedMacFor(
      stored.owner.linkSecret,
      stored.header.envelopeId,
      fileSha256,
    );
    this.host(attempt, { type: "host_landed", saved_mac: toHex(mac) });
  }

  /** What Studio pickup would read back from the bucket. */
  async decrypt(attempt: string, inboxSk: Uint8Array) {
    this.reconcile(attempt);
    const { header, owner } = this.required(attempt);
    const prefix = this.prefix(owner, header, attempt);
    const ck = await unwrapContentKey(inboxSk, header, "inbox");
    const sealed = this.bucket.get(`${prefix}m.bin`);
    if (!sealed) throw new Error("no manifest");
    const manifest = await openManifest(ck, header, sealed);
    const parts: Uint8Array[] = [];
    for (let seq = 0; seq < partCount(header.wavByteLength); seq += 1) {
      const name = `p${String(seq).padStart(5, "0")}.bin`;
      const part = this.bucket.get(prefix + name);
      if (!part) throw new Error(`no part ${seq}`);
      parts.push(await openPart(ck, header, manifest, seq, part));
    }
    const pcm = concatBytes(...parts);
    return { manifest, wav: concatBytes(pcmWavHeader(pcm.length), pcm) };
  }

  async intent(auth: Auth, header: Uint8Array): Promise<Reply<null>> {
    return read(this.intentRaw(auth, header), refOf(header), () => null);
  }

  intentRaw(auth: Auth, header: Uint8Array): RawReply {
    this.record("intent", [auth.capabilityId, auth.capToken, header]);
    if (this.offline) return offline();
    const owner = this.authorize(auth);
    const attempt = toHex(headerHash(header));
    const parsed = parsedOrNull(header);
    if (!parsed) return unstartable(attempt, "unknown_suite");
    if (this.foreign(owner, parsed)) {
      return unstartable(attempt, "out_of_scope");
    }
    const answer = decideIntent(
      this.entitlement,
      owner.cap,
      owner.state,
      parsed,
      attempt,
      this.now(),
    );
    if (answer.kind !== "grant") {
      return this.reply(owner, attempt, parsed, null, answer);
    }
    owner.state = answer.capState;
    if (!this.envelopes.has(attempt)) {
      this.envelopes.set(attempt, {
        owner,
        raw: header.slice(),
        header: parsed,
        envelope: startEnvelope(parsed, this.now()),
      });
    }
    return this.reply(owner, attempt, parsed, null);
  }

  async presign(
    auth: Auth,
    ref: AttemptRef,
    target: Target,
    ctLen: number,
    ctSha256: Uint8Array,
  ): Promise<Reply<PresignedPut>> {
    const sent = this.now();
    const raw = this.presignRaw(auth, ref.attempt, target, ctLen, ctSha256);
    return read(raw, ref, (value) => decodePresigned(value, sent));
  }

  presignRaw(
    auth: Auth,
    attempt: string,
    target: Target,
    ctLen: number,
    ctSha256: Uint8Array,
  ): RawReply {
    this.record("presign", [
      auth.capabilityId,
      auth.capToken,
      attempt,
      target,
      ctLen,
      ctSha256,
    ]);
    if (this.offline) return offline();
    const owner = this.authorize(auth);
    const stored = this.held(owner, attempt);
    const answer = this.presignRefusal
      ? {
          kind: "refused" as const,
          reason: this.presignRefusal,
          revocation: null,
        }
      : decidePresign(
          this.entitlement,
          owner.cap,
          owner.state,
          stored.envelope,
          target,
          ctLen,
          toHex(ctSha256),
          attempt,
          this.now(),
        );
    if (answer.kind !== "grant") {
      if (answer.reason === "part_conflict") {
        this.advance(attempt, { type: "presign_conflicted" });
      }
      return this.reply(owner, attempt, stored.header, null, answer);
    }
    const url = `https://bucket.test/${answer.key}?${this.grants.size}`;
    const expiresInMs = answer.ttlS * 1000;
    this.grants.set(url, {
      key: answer.key,
      attempt,
      target,
      sha: toHex(ctSha256),
      expiresMs: this.now() + expiresInMs,
    });
    return this.reply(owner, attempt, stored.header, {
      url,
      headers: { "if-none-match": "*" },
      expiresInMs,
    });
  }

  async put(url: PresignedPut, body: Sealed): Promise<PutResult> {
    this.record("put", [url.url, body]);
    if (this.offline) return "failed";
    if (this.putAnswer) return this.putAnswer;
    const grant = this.grants.get(url.url);
    if (!grant) return "failed";
    if (this.now() >= grant.expiresMs) return "expired";
    if (this.bucket.has(grant.key)) return "exists";
    if (toHex(sha256(body)) !== grant.sha) return "failed";
    this.bucket.set(grant.key, body.slice());
    return "stored";
  }

  async complete(auth: Auth, ref: AttemptRef): Promise<Reply<null>> {
    return read(this.completeRaw(auth, ref.attempt), ref, () => null);
  }

  completeRaw(auth: Auth, attempt: string): RawReply {
    this.record("complete", [auth.capabilityId, auth.capToken, attempt]);
    if (this.offline) return offline();
    const owner = this.authorize(auth);
    const stored = this.held(owner, attempt);
    this.reconcile(attempt);
    const next = requestComplete(owner.state, stored.envelope, this.now());
    if (next.kind !== "rejected") this.keep(attempt, stored, next);
    return this.reply(owner, attempt, stored.header, null);
  }

  async status(
    auth: Auth,
    headers: readonly Uint8Array[],
  ): Promise<Reply<null>[]> {
    const raw = this.statusRaw(auth, headers);
    return raw.map((reply, at) =>
      read(reply, refOf(headers[at] as Uint8Array), () => null),
    );
  }

  statusRaw(auth: Auth, headers: readonly Uint8Array[]): RawReply[] {
    this.record("status", [auth.capabilityId, auth.capToken, ...headers]);
    if (this.offline) return headers.map(() => offline());
    const owner = this.authorize(auth);
    return headers.map((raw) => {
      const attempt = toHex(headerHash(raw));
      const parsed = parsedOrNull(raw);
      if (!parsed || this.foreign(owner, parsed)) {
        const reason = parsed ? "out_of_scope" : "unknown_suite";
        const { snapshot } = unstartable(attempt, reason);
        return { kind: "ok", value: null, snapshot };
      }
      this.reconcile(attempt);
      return this.reply(owner, attempt, parsed, null);
    });
  }

  async withdraw(auth: Auth, takeRef: Uint8Array): Promise<WithdrawReply> {
    return decodeWithdraw(this.withdrawRaw(auth, takeRef));
  }

  withdrawRaw(auth: Auth, takeRef: Uint8Array): { kind: "ok" } | Unanswered {
    this.record("withdraw", [auth.capabilityId, auth.capToken, takeRef]);
    if (this.offline) return offline();
    const owner = this.authorize(auth);
    const take = toHex(takeRef);
    const withdrawn = owner.state.revocations.some(
      (item) =>
        item.kind === "guest_withdrew" && item.take_refs?.includes(take),
    );
    if (owner.cap.take_refs.includes(take) && !withdrawn) {
      this.revoke(auth.capabilityId, {
        kind: "guest_withdrew",
        at_ms: this.now(),
        seq: owner.state.revocations.length + 1,
        take_refs: [take],
      });
    }
    return { kind: "ok" };
  }

  async keys(auth: Auth, _signal?: AbortSignal): Promise<KeysReply> {
    return decodeKeys(this.keysRaw(auth));
  }

  keysRaw(auth: Auth): { kind: "ok"; publicKeys: string } | Unanswered {
    this.record("keys", [auth.capabilityId, auth.capToken]);
    if (this.offline && !this.keysWhileOffline) return offline();
    // A lying broker answers whatever it is asked, token or not.
    const keys = this.keysOverride ?? this.authorize(auth).keys;
    return { kind: "ok", publicKeys: toHex(keys) };
  }

  /** Throws `UnauthorizedError` unless the token is the capability's. */
  check(auth: Auth): void {
    this.authorize(auth);
  }

  private record(method: string, values: unknown[]): void {
    this.log.push({ method, values });
  }

  private owner(capabilityId: Uint8Array): Registered {
    const found = this.capabilities.get(toHex(capabilityId));
    if (!found) throw new UnauthorizedError("unknown capability");
    return found;
  }

  private authorize(auth: Auth): Registered {
    const found = this.owner(auth.capabilityId);
    if (toHex(auth.capToken) !== found.token) {
      throw new UnauthorizedError("bad token");
    }
    return found;
  }

  private required(attempt: string): Stored {
    const stored = this.envelopes.get(attempt);
    if (!stored) throw new NotFoundError("unknown attempt");
    return stored;
  }

  private held(owner: Registered, attempt: string): Stored {
    const stored = this.required(attempt);
    if (stored.owner !== owner) throw new NotFoundError("unknown attempt");
    return stored;
  }

  private foreign(owner: Registered, header: InboxHeader): boolean {
    return toHex(header.capabilityId) !== owner.cap.capability_id;
  }

  private prefix(
    owner: Registered,
    header: InboxHeader,
    attempt: string,
  ): string {
    const ids = [header.capabilityId, header.envelopeId].map(toHex);
    return `inbox/${owner.cap.workspace_ref}/${ids.join("/")}/${attempt}/`;
  }

  private advance(attempt: string, event: BrokerEvent): void {
    const stored = this.envelopes.get(attempt);
    if (!stored) return;
    const next = apply(stored.envelope, event, this.now());
    if (next.kind !== "rejected") this.keep(attempt, stored, next);
  }

  private keep(attempt: string, stored: Stored, next: Envelope): void {
    stored.envelope = next;
    if (next.kind === "closed" || next.kind === "saved") {
      stored.owner.state = {
        ...stored.owner.state,
        closed: new Set([...stored.owner.state.closed, attempt]),
      };
    }
  }

  private reconcile(attempt: string): void {
    const stored = this.envelopes.get(attempt);
    if (!stored) return;
    const prefix = this.prefix(stored.owner, stored.header, attempt);
    for (const [key, body] of this.bucket) {
      if (!key.startsWith(prefix)) continue;
      const name = key.slice(prefix.length);
      const found = { ct_len: body.length, ct_sha256: this.digestOf(body) };
      this.advance(
        attempt,
        name === "m.bin"
          ? { type: "manifest_staged", ...found }
          : {
              type: "part_arrived",
              seq: Number(name.slice(1, 6)),
              ...found,
            },
      );
    }
  }

  /** Every status reconciles; a stored object is hashed once. */
  private digestOf(body: Uint8Array): string {
    let digest = this.digests.get(body);
    if (!digest) {
      digest = toHex(sha256(body));
      this.digests.set(body, digest);
    }
    return digest;
  }

  private reply(
    owner: Registered,
    attempt: string,
    header: InboxHeader,
    value: unknown,
    refusal?: Refusal,
  ): RawReply {
    const stored = this.envelopes.get(attempt);
    if (stored) {
      const settled = settle(stored.owner.state, stored.envelope, this.now());
      this.keep(attempt, stored, settled);
    }
    const view = stored ? stateView(stored.envelope) : null;
    const blank = new Uint8Array(wrapLen(header.suiteId));
    const fresh = encodeHeader({
      ...header,
      wrapInbox: blank,
      wrapRecovery: blank,
    });
    const next = decideIntent(
      this.entitlement,
      owner.cap,
      owner.state,
      parseHeader(fresh),
      toHex(headerHash(fresh)),
      this.now(),
    );
    const snapshot = {
      attempt,
      state: view,
      next:
        next.kind === "grant"
          ? { kind: "grant" }
          : {
              kind: "refused",
              reason: next.reason,
              revocation: next.revocation,
            },
    };
    return refusal
      ? {
          kind: "refused",
          refused: {
            reason: refusal.reason,
            revocation: refusal.revocation,
          },
          snapshot,
        }
      : { kind: "ok", value, snapshot };
  }
}

/** A header the broker will not start: nothing is stored for it. */
function unstartable(attempt: string, reason: string) {
  const refused = { reason, revocation: null };
  const snapshot = {
    attempt,
    state: null,
    next: { kind: "refused", ...refused },
  };
  return { kind: "refused" as const, refused, snapshot };
}

/** Null for a header of another suite; anything else unparsable is bad. */
function parsedOrNull(header: Uint8Array): InboxHeader | null {
  try {
    return parseHeader(header);
  } catch (error) {
    if ((error as { code?: string }).code === "inbox_unknown_suite") {
      return null;
    }
    throw new BadRequestError("header");
  }
}

function refOf(header: Uint8Array): AttemptRef {
  const parsed = parsedOrNull(header);
  return {
    attempt: toHex(headerHash(header)),
    partCount: parsed ? partCount(parsed.wavByteLength) : 0,
  };
}

function read<T>(
  raw: RawReply,
  ref: AttemptRef,
  value: (raw: unknown) => T | undefined,
): Reply<T> {
  return raw.kind === "unreachable" ? raw : decodeReply(raw, ref, value);
}

function offline(): Unanswered {
  return { kind: "unreachable", retryAfterMs: null };
}
