/**
 * Three guests of two sessions in one browser: one database, one file store, one
 * broker. It drives the clients only as a person, the host and bad luck can, and
 * checks what must hold after every step.
 */

import { forceCloseDatabase, IDBFactory } from "fake-indexeddb";
import { expect } from "vitest";
import {
  type AttemptStore,
  createAttemptStore,
  StoreBlockedError,
} from "../../record/inbox/attemptStore";
import type { InboxBroker } from "../../record/inbox/broker";
import { digestWav } from "../../record/inbox/digest.worker";
import { takeRefFor } from "../../record/inbox/keys";
import { COPY_WITHDRAWN } from "../../record/inbox/receipt";
import type { Attempt } from "../../record/inbox/records";
import { stateRank } from "../../record/inbox/reduce";
import { PCM_PART_BYTES, toHex } from "../../record/inbox/wire";
import { keeperMetaPath, keeperWavPath } from "../../record/keeper/store";
import type { LinkKeys } from "./fakeBroker";
import { FakeLocks } from "./fakeLocks";
import { seedKeeper } from "./keeperRig";
import { createRig, fragmentOf, INBOX_SK, LINK } from "./rig";
import { accept, hexBytes, openAndAccept, swapped, tabs } from "./scenarios";

export const GUESTS = [
  { sessionId: "sess-1", participantId: "p_0a1b2c3d" },
  { sessionId: "sess-1", participantId: "p_ffffffff" },
  { sessionId: "sess-2", participantId: "p_0a1b2c3d" },
] as const;

type Client = ReturnType<ReturnType<typeof createRig>["client"]>;

/** `delay` answers after a later step; `late` acts now and answers then. */
export type FaultMode = "before" | "after" | "unreadable" | "delay" | "late";

export const BROKER_PORTS = [
  "intent",
  "presign",
  "put",
  "complete",
  "status",
  "withdraw",
] as const;
export const SINK_PORTS = ["read", "readBlob"] as const;
/** Ports whose answer can be held while other things happen. */
export const SLOW_PORTS: readonly string[] = [...BROKER_PORTS, "digest"];
export const STORE_PORTS = [
  "links",
  "currents",
  "freeze",
  "get",
  "all",
  "commit",
  "withdraw",
  "withdrawals",
  "confirmWithdrawal",
  "requests",
  "requestTryNow",
  "requestRestart",
  "status",
  "putStatus",
] as const;
export type Port =
  | "digest"
  | (typeof BROKER_PORTS)[number]
  | (typeof SINK_PORTS)[number]
  | (typeof STORE_PORTS)[number];

/* The model's own, so a product that names takes wrongly is not followed. */
const takeKey = (guest: string, take: number): string => `${guest}/${take}`;

const link = (guest: number, which: number): LinkKeys => ({
  ...LINK,
  sessionId: GUESTS[guest]?.sessionId as string,
  capabilityId: new Uint8Array(16).fill(16 * (guest + 1) + which),
  linkSecret: new Uint8Array(32).fill(16 * (guest + 1) + which),
});

const guestKey = (guest: number): string => {
  const who = GUESTS[guest] as (typeof GUESTS)[number];
  return `${who.sessionId}/${who.participantId}`;
};

export async function createModelWorld(options: {
  locks: boolean;
  channel: boolean;
}) {
  const r = createRig();
  const locks = options.locks ? new FakeLocks() : null;
  const factory = new IDBFactory();
  const databases: IDBDatabase[] = [];
  const spied = {
    open: (name: string, version?: number) => {
      const request = factory.open(name, version);
      request.addEventListener("success", () => databases.push(request.result));
      return request;
    },
  } as unknown as IDBFactory;
  const truth = createAttemptStore(factory);
  const armed: { port: Port; mode: FaultMode }[] = [];
  const held: (() => void)[] = [];
  const locked = new Set<string>();
  const clients: { guest: number; inbox: Client | null }[] = [];
  const violations: string[] = [];
  const asked = new Set<string>();
  /** When each withdrawal took effect, on the wall clock. */
  const resolved = new Map<string, number>();
  const landed = new Set<string>();
  const restarts = new Map<string, Set<string>>();
  const accepted = new Set<string>();
  const digests = new Map<string, string>();
  const ranks = new Map<string, number>();
  const superseded = new Set<string>();
  const takes = new Map<string, string>();
  const withdrawnAtBroker = new Set<string>();
  let calls = 0;
  let extraTakes = 0;
  let bucketHangs = false;

  for (const [guest] of GUESTS.entries()) {
    for (const which of [0, 1, 2]) {
      const made = link(guest, which);
      r.broker.register(made);
      /* Takes 3 and 4 are kept for the last check. */
      for (const take of [0, 1, 2, 3, 4]) {
        takes.set(
          toHex(takeRefFor(made.linkSecret, made.sessionId, take)),
          takeKey(guestKey(guest), take),
        );
      }
    }
  }

  const fault = (port: Port) => {
    const at = armed.findIndex((entry) => entry.port === port);
    return at < 0 ? null : (armed.splice(at, 1)[0]?.mode ?? null);
  };

  const later = () =>
    new Promise<void>((resolve) => {
      held.push(resolve);
    });

  function faulted<T extends object>(
    target: T,
    names: readonly (Port & keyof T)[],
    failure: (name: Port) => unknown,
  ): T {
    const wrapped = Object.create(target) as T;
    for (const name of names) {
      const real = (
        target[name] as (...args: unknown[]) => Promise<unknown>
      ).bind(target);
      Object.defineProperty(wrapped, name, {
        value: async (...args: unknown[]) => {
          const mode = fault(name);
          if (mode === "before") return failure(name);
          if (mode === "after") {
            await real(...args);
            return failure(name);
          }
          if (mode === "delay") {
            await later();
            /* An aborted request is never sent. */
            const last = args.at(-1);
            if (last instanceof AbortSignal && last.aborted) {
              return failure(name);
            }
          }
          const result = await real(...args);
          if (mode === "late") await later();
          if (mode === "unreadable" && Array.isArray(result)) {
            const [, ...rest] = result;
            return [{ kind: "unreachable", retryAfterMs: null }, ...rest];
          }
          return result;
        },
      });
    }
    return wrapped;
  }

  const unreachable = { kind: "unreachable", retryAfterMs: null } as const;

  /** What the broker is asked, checked as it is asked. */
  const watched: InboxBroker = Object.create(r.broker);
  for (const name of BROKER_PORTS) {
    const real = (
      r.broker[name] as (...args: unknown[]) => Promise<unknown>
    ).bind(r.broker);
    Object.defineProperty(watched, name, {
      value: async (...args: unknown[]) => {
        calls += 1;
        if (name !== "put") {
          const { capabilityId } = args[0] as { capabilityId: Uint8Array };
          if (!accepted.has(toHex(capabilityId))) {
            violations.push(`${name} for a link that is not accepted`);
          }
        }
        if (name === "withdraw") {
          const key = takes.get(toHex(args[1] as Uint8Array)) ?? "unknown";
          if (!asked.has(key)) violations.push(`withdraw not asked: ${key}`);
          const result = await real(...args);
          if ((result as { kind: string }).kind === "ok") {
            withdrawnAtBroker.add(key);
          }
          return result;
        }
        if (name === "presign") {
          const [, attempt, target, , sha] = args as [
            unknown,
            string,
            unknown,
            number,
            Uint8Array,
          ];
          const object = `${attempt} ${JSON.stringify(target)}`;
          const before = digests.get(object);
          if (before !== undefined && before !== toHex(sha)) {
            violations.push(`two plaintexts for ${object}`);
          }
          digests.set(object, toHex(sha));
        }
        if (name === "put" && bucketHangs) await later();
        return real(...args);
      },
    });
  }

  /** A part is judged when the client issues it, not when it arrives. */
  const issued = (url: string): void => {
    const attempt = url.split("/").at(-2) as string;
    const stored = r.broker.envelopes.get(attempt);
    const key = stored ? takes.get(toHex(stored.header.takeRef)) : null;
    if (key && resolved.has(key)) {
      violations.push(`part of a withdrawn take put: ${key}`);
    }
    if (superseded.has(attempt)) {
      violations.push("part of a dropped attempt put");
    }
  };

  const issuing = (broker: InboxBroker): InboxBroker => {
    const outer = Object.create(broker) as InboxBroker;
    Object.defineProperty(outer, "put", {
      value: (...args: Parameters<InboxBroker["put"]>) => {
        issued(args[0].url);
        return broker.put(...args);
      },
    });
    return outer;
  };

  const sink = Object.create(r.sink) as typeof r.sink;
  Object.assign(
    sink,
    faulted(r.sink, [...SINK_PORTS], () => {
      throw new DOMException("locked", "NoModificationAllowedError");
    }),
  );
  for (const name of SINK_PORTS) {
    const real = (sink[name] as (path: string) => Promise<unknown>).bind(
      r.sink,
    );
    const through = Object.getOwnPropertyDescriptor(sink, name)?.value as
      | ((path: string) => Promise<unknown>)
      | undefined;
    Object.defineProperty(sink, name, {
      configurable: true,
      value: (path: string) => {
        if (locked.has(path)) {
          return Promise.reject(
            new DOMException("locked", "NoModificationAllowedError"),
          );
        }
        return (through ?? real)(path);
      },
    });
  }
  Object.defineProperty(sink, "remove", {
    value: (path: string) => {
      if (path.endsWith(".wav") && !landed.has(path)) {
        violations.push(`removed without proof: ${path}`);
      }
      return r.sink.remove(path);
    },
  });

  const open = async (guest: number): Promise<void> => {
    const who = GUESTS[guest] as (typeof GUESTS)[number];
    const store: AttemptStore = faulted(
      createAttemptStore(spied),
      [...STORE_PORTS],
      () => {
        throw new StoreBlockedError();
      },
    );
    const shared = options.channel ? tabs(r).channel : null;
    const inbox = r.client({
      ...who,
      store,
      sink,
      broker: issuing(
        faulted(watched, [...BROKER_PORTS], (name) => {
          if (name === "put") return "failed";
          return name === "status" ? [unreachable] : unreachable;
        }),
      ),
      digest: async (blob) => {
        const mode = fault("digest");
        if (mode === "before") throw new DOMException("gone", "NotFoundError");
        if (mode === "delay" || mode === "late") await later();
        return digestWav(blob);
      },
      locks,
      channel: shared,
    });
    clients.push({ guest, inbox });
    void inbox.start().catch(() => undefined);
  };

  const live = () =>
    clients.filter((c) => c.inbox !== null) as {
      guest: number;
      inbox: Client;
    }[];

  const turn = () => new Promise<void>((resolve) => setImmediate(resolve));

  /** True once `done` settles; false if a held call is in the way. */
  const finished = async (done: Promise<unknown>): Promise<boolean> => {
    let over = false;
    void done.then(() => {
      over = true;
    });
    const start = Date.now();
    for (let turns = 0; !over; turns += 1) {
      if (held.length && turns > 40) return false;
      if (Date.now() - start > 5000) throw new Error(`hangs: ${fingerprint()}`);
      await turn();
    }
    return true;
  };

  const fingerprint = () =>
    `${calls}|${held.length}|${r.clock.pending().join()}|${JSON.stringify(
      live().map((c) => c.inbox.getSnapshot()),
    )}`;

  /** Waits until no tab has work and nothing has changed for a few turns. */
  const settle = async (): Promise<void> => {
    let last = "";
    let rounds = 0;
    for (let still = 0; still < 3; ) {
      if (++rounds > 300) throw new Error(`never settles: ${fingerprint()}`);
      await finished(Promise.all(live().map((c) => c.inbox.whenIdle())));
      await turn();
      const now = fingerprint();
      still = now === last ? still + 1 : 0;
      last = now;
    }
  };

  const advance = async (ms: number): Promise<void> => {
    const end = r.clock.now() + ms;
    await settle();
    for (let fired = 0; ; fired += 1) {
      if (fired > 2000) throw new Error(`timers never rest: ${fingerprint()}`);
      const next = r.clock.nextAt();
      if (next === null || next > end) break;
      r.clock.advance(Math.max(0, next - r.clock.now()));
      await settle();
    }
    r.clock.advance(Math.max(0, end - r.clock.now()));
    await settle();
  };

  const tab = (guest: number, at: number): Client | null => {
    const own = live().filter((c) => c.guest === guest);
    return own.length ? (own[at % own.length]?.inbox as Client) : null;
  };

  const act = async (run: () => Promise<unknown>): Promise<void> => {
    await finished(run().catch(() => undefined));
    await settle();
  };

  const envelopes = () => [...r.broker.envelopes.keys()];

  /** Safety, after every step. */
  const check = async (): Promise<void> => {
    await settle();
    expect(violations).toEqual([]);
    const attempts = await truth.all();
    const currents = await truth.currents();
    const open = new Map<string, Attempt[]>();
    const automatic = new Map<string, number>();
    for (const attempt of attempts) {
      const { segmentKey, linkKey, takeIndex } = attempt.frozen;
      const rank = stateRank(attempt.last?.state ?? null, attempt.proven);
      expect(rank, "state moved down").toBeGreaterThanOrEqual(
        ranks.get(attempt.headerHash) ?? 0,
      );
      ranks.set(attempt.headerHash, rank);
      const guest = segmentKey.split("/", 2).join("/");
      if (resolved.has(takeKey(guest, takeIndex))) {
        expect(attempt.sealing, "a key kept after withdraw").toBeNull();
      }
      if (attempt.sealing) {
        open.set(segmentKey, [...(open.get(segmentKey) ?? []), attempt]);
      }
      if (currents.get(segmentKey) !== attempt.headerHash) {
        superseded.add(attempt.headerHash);
      }
      const pair = `${segmentKey} ${linkKey}`;
      automatic.set(pair, (automatic.get(pair) ?? 0) + 1);
    }
    for (const [segmentKey, list] of open) {
      expect(list.length, "two open attempts for one file").toBe(1);
      expect(currents.get(segmentKey)).toBe(list[0]?.headerHash);
    }
    for (const [pair, count] of automatic) {
      const [segmentKey] = pair.split(" ");
      const again = restarts.get(segmentKey as string)?.size ?? 0;
      expect(count, `automatic attempts for ${pair}`).toBeLessThanOrEqual(
        1 + again,
      );
    }
    await checkRows(attempts);
  };

  const checkRows = async (attempts: Attempt[]): Promise<void> => {
    const byHash = new Map(attempts.map((a) => [a.headerHash, a]));
    for (const { guest, inbox } of live()) {
      const snapshot = inbox.getSnapshot();
      if (!options.channel && !snapshot.leader) continue;
      const status = await truth.status(guestKey(guest));
      for (const row of snapshot.items) {
        const attempt = byHash.get(row.attemptId ?? "");
        if (row.receipt.phase === "saved") {
          expect(landed.has(attempt?.frozen.wavPath ?? "")).toBe(true);
        }
        if (row.receipt.text === COPY_WITHDRAWN) {
          const key = takeKey(guestKey(guest), row.takeIndex);
          expect(withdrawnAtBroker.has(key), "Withdrawn unasked").toBe(true);
        }
        if (!row.receipt.offersRetry || snapshot.blocked) continue;
        const kind = attempt?.last?.state?.kind;
        expect([
          "uploading",
          "staged",
          "picked_up",
          "needs_review",
        ]).not.toContain(kind);
        if (snapshot.leader && locks) {
          expect(status?.silentSince ?? null, "retry while silent").toBeNull();
        }
      }
    }
  };

  /** Faults stop, the page is in front, the host is away, a link is good. */
  const recover = async (): Promise<void> => {
    armed.length = 0;
    locked.clear();
    for (const release of held.splice(0)) release();
    await settle();
    r.set({
      online: true,
      visible: true,
      hostReachable: false,
      capturing: false,
    });
    r.broker.offline = false;
    for (const [guest] of GUESTS.entries()) {
      if (!tab(guest, 0)) await open(guest);
      const inbox = tab(guest, 0) as Client;
      const fresh = link(guest, 2);
      r.broker.renew(fresh.capabilityId);
      accepted.add(toHex(fresh.capabilityId));
      await act(() => openAndAccept(inbox, fresh));
    }
    r.filesChanged();
    r.wake();
    await advance(61 * 60_000);
  };

  /** Progress, once faults have stopped and only the clock moved. */
  const checkProgress = async (): Promise<void> => {
    const attempts = await truth.all();
    const currents = await truth.currents();
    const withdrawals = await truth.withdrawals();
    for (const [guest] of GUESTS.entries()) {
      const rows = (tab(guest, 0) as Client).getSnapshot().items;
      for (const attempt of attempts) {
        const { segmentKey, takeIndex, linkKey, wavPath } = attempt.frozen;
        if (!segmentKey.startsWith(`${guestKey(guest)}/`)) continue;
        const key = takeKey(guestKey(guest), takeIndex);
        const withdrawal = withdrawals.find((w) => w.key === key);
        if (withdrawal) {
          expect(withdrawal.confirmed, `unconfirmed ${key}`).toContain(linkKey);
          continue;
        }
        if (currents.get(segmentKey) !== attempt.headerHash) continue;
        const present = r.sink.files.has(wavPath);
        if (attempt.proven) {
          expect(present, `not released: ${wavPath}`).toBe(false);
          continue;
        }
        const row = rows.find((item) => item.attemptId === attempt.headerHash);
        const at = r.broker.view(attempt.headerHash)?.kind;
        const onHost = ["staged", "picked_up", "needs_review", "saved"];
        if (present && !onHost.includes(at ?? "")) {
          expect(
            ["uploading", "paused"],
            `stalled ${segmentKey} at ${at}: ${row?.receipt.text}`,
          ).not.toContain(row?.receipt.phase);
        }
      }
    }
    for (const { guest } of GUESTS.map((_, guest) => ({ guest }))) {
      const views = live()
        .filter((c) => c.guest === guest)
        .map((c) => c.inbox.getSnapshot().items);
      for (const other of views.slice(1)) expect(other).toEqual(views[0]);
    }
    const before = calls;
    await advance(60 * 60_000);
    const items = (await truth.all()).length + extraTakes + 1;
    expect(calls - before, "calls in an idle hour").toBeLessThanOrEqual(
      60 * items,
    );
  };

  /** An upload that never ends holds back uploads, and nothing else. */
  const checkHungBucket = async (): Promise<void> => {
    await world.record(0, 3, false);
    await advance(60_000);
    bucketHangs = true;
    await world.record(0, 4, false);
    await advance(60_000);
    await world.withdraw(0, 0, 3);
    await advance(60 * 60_000);
    expect(
      withdrawnAtBroker.has(takeKey(guestKey(0), 3)),
      "a withdrawal waited for an upload",
    ).toBe(true);
    await check();
  };

  const world = {
    rig: r,
    check,
    async finish(): Promise<void> {
      await recover();
      await check();
      await checkProgress();
      await check();
      await checkHungBucket();
    },
    stop(): void {
      r.stopAll();
    },

    advance,
    async flip(
      flag: "online" | "visible" | "hostReachable" | "capturing",
    ): Promise<void> {
      r.set({ [flag]: !r.flags[flag] });
      if (flag === "online") r.broker.offline = !r.flags.online;
      await settle();
    },
    async record(
      guest: number,
      take: number,
      twoParts: boolean,
    ): Promise<void> {
      const who = GUESTS[guest] as (typeof GUESTS)[number];
      const next = await r.sink.nextSegmentIndex(
        who.sessionId,
        take,
        who.participantId,
      );
      if (next >= 2) return;
      /* A take withdrawn and gone for a month is forgotten; nothing adds to it. */
      const at = resolved.get(takeKey(guestKey(guest), take));
      if (at !== undefined && r.clock.now() - at >= 29 * 24 * 3_600_000) return;
      extraTakes += 1;
      await seedKeeper(r.sink, {
        ...who,
        takeIndex: take,
        segmentIndex: next,
        seed: 16 * guest + 4 * take + next + 1,
        pcmLength: twoParts ? PCM_PART_BYTES + 100 : 600,
      });
      r.filesChanged();
      await settle();
    },
    async openLink(
      guest: number,
      at: number,
      which: number,
      change: boolean,
      agree: boolean,
    ): Promise<void> {
      const inbox = tab(guest, at);
      if (!inbox) return;
      const plain = link(guest, which);
      const made = change ? swapped(plain) : plain;
      await act(async () => {
        await inbox.openLink(fragmentOf(made));
        if (!agree) return;
        accepted.add(toHex(made.capabilityId));
        await accept(inbox, made);
      });
    },
    async withdraw(guest: number, at: number, take: number): Promise<void> {
      const inbox = tab(guest, at);
      if (!inbox) return;
      const key = takeKey(guestKey(guest), take);
      asked.add(key);
      await act(async () => {
        await inbox.withdraw(take);
        if (!resolved.has(key)) resolved.set(key, r.clock.now());
      });
    },
    async sendAgain(guest: number, at: number, row: number): Promise<void> {
      const inbox = tab(guest, at);
      const items = inbox?.getSnapshot().items ?? [];
      const offered = items.filter((item) => item.receipt.offersRetry);
      const item = offered[row % Math.max(1, offered.length)];
      if (!inbox || !item?.attemptId) return;
      const known = restarts.get(item.segmentKey) ?? new Set();
      restarts.set(item.segmentKey, known.add(item.attemptId));
      await act(() => inbox.sendAgain(item.attemptId as string));
    },
    async tryNow(guest: number, at: number): Promise<void> {
      const inbox = tab(guest, at);
      if (inbox) await act(() => inbox.tryNow());
    },
    async tab(
      guest: number,
      at: number,
      change: "open" | "close" | "reload",
    ): Promise<void> {
      const own = live().filter((c) => c.guest === guest);
      if (change === "open") {
        if (own.length < 2) await open(guest);
      } else if (own.length) {
        const chosen = own[at % own.length] as (typeof own)[number];
        chosen.inbox.stop();
        const entry = clients.find((c) => c.inbox === chosen.inbox);
        if (entry) entry.inbox = null;
        if (change === "reload") await open(guest);
      }
      await settle();
    },
    async host(
      at: number,
      event: "fetch" | "land" | "refuse" | "retire" | "review",
    ): Promise<void> {
      const attempt = envelopes()[at % Math.max(1, envelopes().length)];
      if (!attempt) return;
      if (event === "land") {
        const stored = (await truth.all()).find(
          (a) => a.headerHash === attempt,
        );
        if (!stored) return;
        const staged = r.broker.view(attempt)?.kind === "staged";
        if (staged) await r.broker.decrypt(attempt, INBOX_SK);
        landed.add(stored.frozen.wavPath);
        r.broker.land(attempt, hexBytes(toHex(stored.frozen.fileSha256)));
      } else if (event === "fetch") {
        r.broker.host(attempt, { type: "host_fetched" });
      } else if (event === "refuse") {
        r.broker.host(attempt, { type: "host_refused", kind: "bad_digest" });
      } else if (event === "review") {
        r.broker.host(attempt, {
          type: "host_needs_review",
          reason: "unknown_session",
        });
      } else {
        const header = r.broker.envelopes.get(attempt)?.header;
        if (!header) return;
        r.broker.host(attempt, {
          type: "key_retired",
          key_id: toHex(header.inboxKeyId),
        });
      }
      await settle();
    },
    async capability(
      guest: number,
      which: number,
      change: "revoke" | "renew",
    ): Promise<void> {
      const { capabilityId } = link(guest, which);
      if (change === "renew") r.broker.renew(capabilityId);
      else {
        r.broker.revoke(capabilityId, {
          kind: "link",
          at_ms: r.clock.now(),
          seq: 99,
          take_refs: null,
        });
      }
      await settle();
    },
    async fault(port: Port, mode: FaultMode): Promise<void> {
      armed.push({ port, mode });
      await settle();
    },
    async release(): Promise<void> {
      held.shift()?.();
      await settle();
    },
    async lock(guest: number): Promise<void> {
      const who = GUESTS[guest] as (typeof GUESTS)[number];
      const path = keeperWavPath({ ...who, takeIndex: 0, segmentIndex: 0 });
      if (locked.has(path)) locked.delete(path);
      else locked.add(path);
      await settle();
    },
    async closeDatabase(): Promise<void> {
      for (const db of databases.splice(0)) {
        forceCloseDatabase(
          db as unknown as Parameters<typeof forceCloseDatabase>[0],
        );
      }
      await settle();
    },
    async directRoute(guest: number, take: number): Promise<void> {
      const who = GUESTS[guest] as (typeof GUESTS)[number];
      const path = keeperWavPath({
        ...who,
        takeIndex: take,
        segmentIndex: 0,
      });
      if (!r.flags.hostReachable) return;
      if (!(await r.sink.read(keeperMetaPath(path)))) return;
      r.sink.files.delete(path);
      r.filesChanged();
      await settle();
    },
    async jump(ms: number): Promise<void> {
      /* A wall clock is wrong by days or years, but not from before 1970. */
      if (r.clock.now() + ms > 100 * 24 * 3_600_000) r.clock.jumpWall(ms);
      await settle();
    },

    /** Every run starts with one guest who has agreed and recorded once. */
    async begin(): Promise<void> {
      await open(0);
      await world.record(0, 0, false);
      await world.openLink(0, 0, 0, false, true);
    },
  };
  return world;
}

export type ModelWorld = Awaited<ReturnType<typeof createModelWorld>>;
