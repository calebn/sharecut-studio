/**
 * The guest inbox client: one tab sends at a time, every tab can read and ask.
 * State lives in the attempt store; what is held here is only this page's
 * schedule.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import { createKeeperReclaimTracker } from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type {
  Attempt,
  AttemptStore,
  LinkRecord,
  SendingStatus,
} from "./attemptStore";
import type { Auth, InboxBroker, Reply } from "./broker";
import type { DigestWav } from "./digestClient";
import { capTokenFor } from "./keys";
import { REASON_CLASS, type Refused } from "./policy";
import { prepareAttempt } from "./prepare";
import { disclosureText } from "./receipt";
import { releaseSaved } from "./release";
import { createScanner, type Unusable } from "./scan";
import {
  backoffMs,
  type Clock,
  createWakeGate,
  type WakeSources,
} from "./schedule";
import { absorb, driveAttempt, type SendDeps, type SendResult } from "./send";
import { listSources, probeLocalCopy } from "./source";
import {
  type InboxItem,
  itemOf,
  unsavedReceipt,
  unusableReceipt,
} from "./view";
import { fromHex, parseFragment, toHex } from "./wire";

export type { InboxItem } from "./view";

/** A silence shorter than this leaves the last receipt on screen. */
export const UNREACHABLE_AFTER_MS = 10_000;

export type LeaseLocks = {
  request(
    name: string,
    options: { signal: AbortSignal },
    run: () => Promise<void>,
  ): Promise<void>;
};

export type InboxChannel = {
  post(): void;
  listen(run: () => void): () => void;
};

export type InboxDeps = {
  broker: InboxBroker;
  store: AttemptStore;
  sink: ByteSink;
  digest: DigestWav;
  random: (size: number) => Uint8Array;
  clock: Clock;
  jitter: () => number;
  locks: LeaseLocks | null;
  channel: InboxChannel | null;
  sessionId: string;
  participantId: string;
  online: () => boolean;
  visible: () => boolean;
  capturing: () => boolean;
  hostReachable: () => boolean;
  inputDevice: () => string;
  persist: () => Promise<boolean>;
  wake: WakeSources;
};

export type InboxSnapshot = {
  items: readonly InboxItem[];
  /** A capability id whose disclosure the guest still has to accept. */
  needsAcceptance: string | null;
  leader: boolean;
  blocked: boolean;
};

export type GuestInbox = ReturnType<typeof createGuestInbox>;

/** Whether this browser has what the inbox needs to keep a recording safe. */
export function inboxSupported(scope: typeof globalThis = globalThis): boolean {
  return (
    scope.isSecureContext === true &&
    scope.crypto?.subtle !== undefined &&
    scope.indexedDB !== undefined &&
    scope.navigator?.storage?.getDirectory !== undefined
  );
}

type Memory = {
  refused: Refused | null;
  at: number;
  step: number;
  replay: boolean;
  stuck: boolean;
  landed: number;
  confirmed: Set<number>;
  withdrawn: boolean;
};

type Loaded = {
  links: LinkRecord[];
  /** The current attempt of each segment of this guest. */
  attempts: Attempt[];
};

function waitingOnHost(attempt: Attempt): boolean {
  const kind = attempt.last?.state?.kind;
  return kind === "staged" || kind === "picked_up" || kind === "needs_review";
}

function sendable(attempt: Attempt): boolean {
  const state = attempt.last?.state ?? null;
  return (
    !attempt.ended &&
    !attempt.withdrawRequested &&
    attempt.sealing !== null &&
    (state === null || state.kind === "uploading")
  );
}

function landedCount(attempt: Attempt | "lost"): number {
  const state = attempt === "lost" ? null : attempt.last?.state;
  return state?.kind === "uploading"
    ? state.parts.length + (state.manifestStaged ? 1 : 0)
    : 0;
}

function disclosureOf(hostName: string): {
  text: string;
  textSha256: string;
} {
  const text = disclosureText(hostName);
  const textSha256 = toHex(sha256(new TextEncoder().encode(text)));
  return { text, textSha256 };
}

export function createGuestInbox(deps: InboxDeps) {
  const { clock, store } = deps;
  const memory = new Map<string, Memory>();
  const pending = new Map<string, LinkRecord>();
  const listeners = new Set<() => void>();
  const tracker = createKeeperReclaimTracker();
  const wakeGate = createWakeGate(clock);
  const tryGate = createWakeGate(clock);

  let snapshot: InboxSnapshot = {
    items: [],
    needsAcceptance: null,
    leader: false,
    blocked: false,
  };
  let lifetime = new AbortController();
  let driving: AbortController | null = null;
  let chain: Promise<void> = Promise.resolve();
  let detach: (() => void)[] = [];
  let timer: unknown = null;
  let leader = false;
  let pruned = false;
  let blocked = false;
  let blockedStep = 0;
  let retryBlockedAt = 0;
  let failingSince: number | null = null;
  let queueAt = 0;
  let queueStep = 0;
  let pollAt = 0;
  let pollStep = 0;
  let unusable: Unusable[] = [];
  /** The status record as this tab last wrote it. */
  let written: string | null = null;
  let shownSince: number | null = null;
  const guest = `${deps.sessionId}/${deps.participantId}`;

  const answered = (reply: Reply<unknown>): void => {
    if (reply.kind === "unreachable") return;
    failingSince = null;
    queueStep = 0;
    queueAt = 0;
  };
  async function note<T>(sent: Promise<Reply<T>>): Promise<Reply<T>> {
    const reply = await sent;
    const wasSilent = failingSince !== null;
    answered(reply);
    if (wasSilent) await share();
    return reply;
  }
  const broker: InboxBroker = {
    intent: (auth, header, signal) =>
      note(deps.broker.intent(auth, header, signal)),
    presign: (...args) => note(deps.broker.presign(...args)),
    put: (url, body, signal) => deps.broker.put(url, body, signal),
    complete: (auth, attempt, signal) =>
      note(deps.broker.complete(auth, attempt, signal)),
    status: async (auth, headers, signal) => {
      const replies = await deps.broker.status(auth, headers, signal);
      replies.forEach(answered);
      return replies;
    },
    withdraw: (auth, takeRef, signal) =>
      note(deps.broker.withdraw(auth, takeRef, signal)),
  };

  const sending = (): SendingStatus => ({
    failingSince,
    held: Object.fromEntries(
      [...memory].flatMap(([hash, mine]) =>
        mine.refused ? [[hash, mine.refused]] : [],
      ),
    ),
    unusable,
  });

  /** Only the sending tab writes, so waiting tabs read one consistent view. */
  async function share(): Promise<void> {
    if (!leader) return;
    const status = sending();
    const text = JSON.stringify(status);
    if (text === written) return;
    await store.putStatus(guest, status);
    written = text;
    deps.channel?.post();
  }

  const silent = (retryAfterMs: number | null): void => {
    failingSince ??= clock.now();
    queueAt =
      clock.now() +
      backoffMs("unreachable", queueStep, deps.jitter, retryAfterMs);
    queueStep += 1;
  };

  const remember = (hash: string): Memory => {
    let found = memory.get(hash);
    if (!found) {
      found = {
        refused: null,
        at: 0,
        step: 0,
        replay: false,
        stuck: false,
        landed: 0,
        confirmed: new Set(),
        withdrawn: false,
      };
      memory.set(hash, found);
    }
    return found;
  };

  const sendDeps: SendDeps = {
    broker,
    store,
    sink: deps.sink,
    now: () => clock.now(),
    capturing: deps.capturing,
    hostReachable: deps.hostReachable,
    leading: () => leader,
    confirmed: (hash, seq) => remember(hash).confirmed.add(seq),
  };

  const scan = createScanner({
    sink: deps.sink,
    digest: deps.digest,
    store,
    random: deps.random,
    get inputDevice() {
      return deps.inputDevice();
    },
  });

  const authFor = (link: LinkRecord): Auth => ({
    capabilityId: fromHex(link.capabilityId),
    capToken: capTokenFor(link.linkSecret),
  });

  const ours = async (): Promise<LinkRecord[]> =>
    (await store.links()).filter(
      (link) =>
        link.sessionId === deps.sessionId &&
        link.participantId === deps.participantId,
    );

  const activeLink = (links: LinkRecord[]): LinkRecord | null =>
    links
      .filter((link) => link.accepted)
      .sort((a, b) => b.createdAtMs - a.createdAtMs)[0] ?? null;

  const unaccepted = (links: LinkRecord[]): string | null => {
    const [swapped] = pending.keys();
    if (swapped) return swapped;
    const newest = [...links].sort((a, b) => b.createdAtMs - a.createdAtMs)[0];
    return newest && !newest.accepted ? newest.capabilityId : null;
  };

  const load = async (): Promise<Loaded> => {
    const links = await ours();
    const prefix = `${deps.sessionId}/${deps.participantId}/`;
    const attempts: Attempt[] = [];
    for (const attempt of await store.all()) {
      const key = attempt.frozen.segmentKey;
      if (!key.startsWith(prefix)) continue;
      const current = await store.current(key);
      if (current?.headerHash === attempt.headerHash) attempts.push(attempt);
    }
    attempts.sort(
      (a, b) =>
        a.frozen.takeIndex - b.frozen.takeIndex ||
        a.frozen.segmentIndex - b.frozen.segmentIndex,
    );
    return { links, attempts };
  };

  const linkOf = (links: LinkRecord[], attempt: Attempt) =>
    links.find(
      (link) =>
        link.capabilityId === attempt.frozen.capabilityId && link.accepted,
    );

  const settle = async (hash: string, result: SendResult): Promise<void> => {
    const mine = remember(hash);
    const landed = landedCount(await store.get(hash));
    if (landed > mine.landed) mine.step = 0;
    mine.landed = landed;
    const later = (kind: "temporary" | "paused") => {
      mine.at = clock.now() + backoffMs(kind, mine.step, deps.jitter);
      mine.step += 1;
    };
    if (result.kind === "held") return;
    if (result.kind === "unreachable") {
      silent(result.retryAfterMs);
      return;
    }
    mine.refused = null;
    mine.replay = false;
    if (result.kind === "backoff") later("temporary");
    if (result.kind === "staged") {
      pollStep = 0;
      pollAt = clock.now() + backoffMs("poll", 0, deps.jitter);
    }
    if (result.kind !== "refused") return;
    const reason = REASON_CLASS[result.refused.reason];
    if (reason === "ended") return;
    mine.refused = result.refused;
    mine.replay = reason === "paused";
    mine.stuck = reason === "stuck";
    if (reason !== "stuck") later(reason);
  };

  const send = async ({ links, attempts }: Loaded): Promise<boolean> => {
    let sent = false;
    for (const attempt of attempts) {
      if (!leader || deps.hostReachable() || clock.now() < queueAt) break;
      const link = linkOf(links, attempt);
      const mine = remember(attempt.headerHash);
      if (!link || !sendable(attempt)) continue;
      if (mine.stuck || clock.now() < mine.at) continue;
      driving = new AbortController();
      const result = await driveAttempt(
        sendDeps,
        authFor(link),
        attempt.headerHash,
        driving.signal,
        mine.replay,
      );
      await settle(attempt.headerHash, result);
      await share();
      sent = true;
    }
    return sent;
  };

  const withdrawals = async ({ links, attempts }: Loaded): Promise<boolean> => {
    let asked = false;
    for (const attempt of attempts) {
      if (!leader || clock.now() < queueAt) break;
      const link = linkOf(links, attempt);
      const mine = remember(attempt.headerHash);
      const state = attempt.last?.state;
      const settled =
        state?.kind === "saved" ||
        (state?.kind === "closed" && state.cause === "withdrawn");
      if (!link || !attempt.withdrawRequested || settled || mine.withdrawn) {
        continue;
      }
      const auth = authFor(link);
      const { signal } = lifetime;
      asked = true;
      const reply = await broker.withdraw(auth, attempt.frozen.takeRef, signal);
      if (reply.kind === "unreachable") {
        silent(reply.retryAfterMs);
        break;
      }
      if (reply.kind !== "ok") continue;
      const [status] = await broker.status(
        auth,
        [attempt.frozen.header],
        signal,
      );
      if (!status || status.kind === "unreachable") {
        silent(status?.retryAfterMs ?? null);
        break;
      }
      await absorb(store, attempt.headerHash, status, clock.now());
      mine.withdrawn = true;
    }
    return asked;
  };

  const poll = async ({ links, attempts }: Loaded): Promise<boolean> => {
    const waiting = attempts.filter(waitingOnHost);
    if (!waiting.length || !deps.visible()) return false;
    if (clock.now() < pollAt || clock.now() < queueAt) return false;
    for (const link of links) {
      const batch = waiting.filter((a) => linkOf(links, a) === link);
      if (!batch.length) continue;
      const replies = await broker.status(
        authFor(link),
        batch.map((a) => a.frozen.header),
        lifetime.signal,
      );
      for (const [at, attempt] of batch.entries()) {
        const reply = replies[at];
        if (!reply || reply.kind === "unreachable") {
          silent(reply?.retryAfterMs ?? null);
          return true;
        }
        await absorb(store, attempt.headerHash, reply, clock.now());
      }
    }
    pollAt = clock.now() + backoffMs("poll", pollStep + 1, deps.jitter);
    pollStep += 1;
    return true;
  };

  const release = async ({ links, attempts }: Loaded): Promise<void> => {
    for (const attempt of attempts) {
      const link = linkOf(links, attempt);
      if (!leader || !link || attempt.last?.state?.kind !== "saved") continue;
      await releaseSaved(deps.sink, attempt, link, tracker, deps.capturing);
    }
  };

  const emit = (next: InboxSnapshot): void => {
    const changed = JSON.stringify(next) !== JSON.stringify(snapshot);
    if (!changed) return;
    snapshot = next;
    for (const listener of listeners) listener();
    if (leader) deps.channel?.post();
  };

  const publish = async ({ links, attempts }: Loaded): Promise<void> => {
    await share();
    const seen = leader
      ? sending()
      : ((await store.status(guest)) ?? {
          failingSince: null,
          held: {},
          unusable: [],
        });
    shownSince = seen.failingSince;
    const quiet =
      shownSince !== null &&
      (clock.now() - shownSince >= UNREACHABLE_AFTER_MS || !deps.online());
    const items: InboxItem[] = [];
    for (const attempt of attempts) {
      const link = links.find(
        (l) => l.capabilityId === attempt.frozen.capabilityId,
      );
      if (!link) continue;
      const mine = remember(attempt.headerHash);
      const { wavPath, wavByteLength } = attempt.frozen;
      const localCopy = await probeLocalCopy(deps.sink, wavPath, wavByteLength);
      const item = itemOf(attempt, link, {
        localCopy,
        unreachable: quiet,
        refused: seen.held[attempt.headerHash] ?? null,
        confirmed: mine.confirmed,
        withdrawConfirmed: mine.withdrawn,
      });
      items.push(item);
    }
    for (const found of seen.unusable) {
      if (items.some((item) => item.segmentKey === found.segmentKey)) continue;
      items.push({
        ...found,
        receipt: unusableReceipt(),
        withdrawPending: false,
      });
    }
    items.sort(
      (a, b) => a.takeIndex - b.takeIndex || a.segmentIndex - b.segmentIndex,
    );
    emit({ items, needsAcceptance: unaccepted(links), leader, blocked });
  };

  /** Arms one timer for the soonest thing that is not yet due. */
  const arm = (attempts: Attempt[]): void => {
    clock.clearTimeout(timer);
    timer = null;
    if (lifetime.signal.aborted) return;
    const now = clock.now();
    const due: number[] = [];
    if (shownSince !== null) due.push(shownSince + UNREACHABLE_AFTER_MS);
    if (leader) {
      due.push(queueAt);
      if (blocked) due.push(retryBlockedAt);
      for (const attempt of attempts) {
        const mine = remember(attempt.headerHash);
        if (sendable(attempt) && !mine.stuck) due.push(mine.at);
      }
      if (deps.visible() && attempts.some(waitingOnHost)) due.push(pollAt);
    }
    const later = due.filter((at) => at > now);
    if (later.length) {
      timer = clock.setTimeout(() => void tick(), Math.min(...later) - now);
    }
  };

  const pump = async (): Promise<void> => {
    if (lifetime.signal.aborted) return;
    let attempts: Attempt[] = [];
    try {
      // Read first: a lock handed over just now is seen by the check below.
      let loaded: Loaded = await load();
      if (leader) {
        // First: replaces whatever an earlier sending tab left behind.
        await share();
        if (!pruned) {
          await store.prune(clock.now());
          pruned = true;
        }
        const links = await ours();
        const link = activeLink(links);
        if (link) {
          const withdrawn = new Set(links.flatMap((l) => l.withdrawnTakes));
          unusable = await scan(link, withdrawn);
        }
        loaded = await load();
        for (const phase of [withdrawals, send, poll]) {
          if (await phase(loaded)) loaded = await load();
        }
        await release(loaded);
      }
      attempts = loaded.attempts;
      blocked = false;
      blockedStep = 0;
      await publish(loaded);
    } catch {
      blocked = true;
      retryBlockedAt =
        clock.now() + backoffMs("temporary", blockedStep, deps.jitter);
      blockedStep += 1;
      emit({
        ...snapshot,
        blocked,
        items: snapshot.items.map((item) =>
          item.receipt.phase === "uploading"
            ? { ...item, receipt: unsavedReceipt("present") }
            : item,
        ),
      });
    }
    arm(attempts);
  };

  function tick(): Promise<void> {
    chain = chain.then(pump);
    return chain;
  }

  const hurry = async (includeStuck: boolean): Promise<void> => {
    if (!(includeStuck ? tryGate : wakeGate)()) return;
    queueAt = 0;
    pollAt = 0;
    retryBlockedAt = 0;
    for (const mine of memory.values()) {
      mine.at = 0;
      if (includeStuck) mine.stuck = false;
    }
    await tick();
  };

  const lead = (): void => {
    if (!deps.locks) {
      leader = true;
      return;
    }
    const { signal } = lifetime;
    const name = `sharecut-guest-inbox:${deps.sessionId}:${deps.participantId}`;
    deps.locks
      .request(name, { signal }, async () => {
        leader = true;
        written = null;
        const released = new Promise((resolve) =>
          signal.addEventListener("abort", resolve, { once: true }),
        );
        await tick();
        await released;
      })
      .catch(() => undefined);
  };

  return {
    /** Remembers a link. Nothing is sent under it until it is accepted. */
    async openLink(fragment: string): Promise<void> {
      const parsed = parseFragment(fragment);
      const capabilityId = toHex(parsed.capabilityId);
      const links = await ours();
      const known = links.find((link) => link.capabilityId === capabilityId);
      const same =
        known &&
        toHex(known.linkSecret) === toHex(parsed.linkSecret) &&
        toHex(known.inboxPk) === toHex(parsed.inboxPk) &&
        toHex(known.recoveryPk) === toHex(parsed.recoveryPk);
      if (same) return;
      const record: LinkRecord = {
        capabilityId,
        linkSecret: parsed.linkSecret,
        inboxPk: parsed.inboxPk,
        recoveryPk: parsed.recoveryPk,
        sessionId: deps.sessionId,
        participantId: deps.participantId,
        accepted: null,
        withdrawnTakes: known?.withdrawnTakes ?? [],
        createdAtMs: clock.now(),
      };
      if (known) pending.set(capabilityId, record);
      else await store.putLink(record);
      await tick();
    },

    disclosure: disclosureOf,

    /** The only way sending starts. It binds the link's id and both keys. */
    async acceptDisclosure(
      capabilityId: string,
      hostName: string,
      textSha256: string,
    ): Promise<void> {
      if (textSha256 !== disclosureOf(hostName).textSha256) {
        throw new Error("that hash is not of the disclosure for this host");
      }
      const record =
        pending.get(capabilityId) ??
        (await ours()).find((link) => link.capabilityId === capabilityId);
      if (!record) throw new Error("no such link");
      await store.putLink({
        ...record,
        accepted: { textSha256, atMs: clock.now() },
      });
      pending.delete(capabilityId);
      await deps.persist().catch(() => false);
      deps.channel?.post();
    },

    async start(): Promise<void> {
      lifetime = new AbortController();
      detach = [deps.wake.subscribe(() => void hurry(false))];
      if (deps.channel) detach.push(deps.channel.listen(() => void tick()));
      lead();
      await tick();
    },

    stop(): void {
      lifetime.abort();
      driving?.abort();
      leader = false;
      clock.clearTimeout(timer);
      for (const undo of detach) undo();
      detach = [];
    },

    tick,

    tryNow: (): Promise<void> => hurry(true),

    async sendAgain(segmentKey: string): Promise<void> {
      const item = snapshot.items.find((i) => i.segmentKey === segmentKey);
      if (!item?.receipt.offersRetry) return;
      const link = activeLink(await ours());
      const current = await store.current(segmentKey);
      if (!link || !current) return;
      const source = (
        await listSources(deps.sink, deps.sessionId, deps.participantId)
      ).find(
        (s) =>
          s.takeIndex === item.takeIndex &&
          s.segmentIndex === item.segmentIndex,
      );
      if (!source) return;
      await prepareAttempt(
        {
          sink: deps.sink,
          digest: deps.digest,
          store,
          random: deps.random,
          inputDevice: deps.inputDevice(),
        },
        link,
        source,
        current.headerHash,
      );
      deps.channel?.post();
      await tick();
    },

    /** Stops sending the take at once. "Withdrawn" waits for the broker. */
    async withdraw(takeIndex: number): Promise<void> {
      for (const link of await ours()) {
        if (link.withdrawnTakes.includes(takeIndex)) continue;
        await store.putLink({
          ...link,
          withdrawnTakes: [...link.withdrawnTakes, takeIndex],
        });
      }
      for (const attempt of await store.all()) {
        if (attempt.frozen.takeIndex !== takeIndex) continue;
        await store.mutate(attempt.headerHash, () => ({
          withdrawRequested: true,
        }));
      }
      driving?.abort();
      deps.channel?.post();
      await tick();
    },

    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },

    getSnapshot: (): InboxSnapshot => snapshot,
  };
}
