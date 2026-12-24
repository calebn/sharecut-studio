/**
 * One scheduler for one `start()`: it reads the world, asks `plan`, runs the
 * effects in their lanes, arms one timer and publishes the snapshot.
 */

import { StoreBlockedError, withdrawalKey } from "./attemptStore";
import { createEffects } from "./effects";
import { createMemory } from "./memory";
import { type Effect, type Lane, type Plan, plan } from "./plan";
import type { InboxChannel, InboxDeps } from "./ports";
import { createPresence, type PageFacts } from "./presence";
import type { SendingStatus } from "./records";
import {
  createWakeGate,
  type Deadline,
  deadline,
  isDue,
  MAX_WAIT_MS,
  type Signal,
} from "./schedule";
import { type FileFact, localCopyOf, takesOnDisk } from "./source";
import {
  type AcceptancePrompt,
  blockedItems,
  type InboxItem,
  itemsOf,
  linkInForce,
  needsAcceptance,
  UNREACHABLE_AFTER_MS,
} from "./view";
import { probeAttempts, readFiles, readStored, type Stored } from "./world";

export type InboxSnapshot = {
  items: readonly InboxItem[];
  /** The link whose disclosure the guest still has to accept. */
  needsAcceptance: AcceptancePrompt | null;
  leader: boolean;
  blocked: boolean;
  /** An accepted link sends nothing from here: another tab is holding it. */
  heldElsewhere: boolean;
};

const SILENT: SendingStatus = {
  silentSince: null,
  answeredAtMs: null,
  items: {},
  unusable: {},
};

export function createLoop(
  deps: InboxDeps,
  publish: (snapshot: InboxSnapshot) => void,
  latest: () => InboxSnapshot,
) {
  const { clock, store } = deps;
  const lifetime = new AbortController();
  const presence = createPresence(deps, () => void poke());
  /** The page facts of the last pass. */
  let seen: PageFacts | null = null;
  const memory = createMemory(clock, deps.jitter);
  const hashed = new Map<string, string>();
  const running = new Map<
    Lane,
    { effect: Effect; abort: AbortController; done: Promise<void> }
  >();
  const wake = createWakeGate(clock, () => memory.hurry(false));
  const tryNow = createWakeGate(clock, () => memory.hurry(true));
  const channel: InboxChannel | null = deps.channel?.() ?? null;
  const detach: (() => void)[] = [];
  let timer: unknown = null;
  let leader = false;
  /** Set once the sender has taken over what the last one stored. */
  let sending = false;
  let pruned = false;
  let dirty = false;
  let passing: Promise<void> | null = null;
  let files: FileFact[] = [];
  let tried: number | null = null;
  let offlineSince = deps.online.get() ? null : clock.now();
  let blockedAt: Deadline | null = null;
  let blockedStep = 0;
  /** The status record as this tab last wrote it. */
  let written: string | null = null;
  /** Local copies as last seen, for when the database cannot be read. */
  let copies = new Map<string, "present" | "absent" | "unknown">();

  const stopped = (): boolean => lifetime.signal.aborted;

  const effects = createEffects({
    deps,
    memory,
    hashed,
    leading: () => leader && !stopped(),
    page: presence.get,
    changed: () => void poke(),
  });

  const blocked = (): void => {
    blockedAt = deadline(clock, "temporary", blockedStep++, deps.jitter);
  };

  const launch = (planned: Plan): void => {
    for (const effect of planned.run) {
      if (running.has(effect.lane)) continue;
      if (effect.lane === "control" || effect.lane === "upload") {
        if (memory.broker.silentSince !== null) {
          memory.broker.after = effect.item;
        }
      }
      const abort = new AbortController();
      const done = effects(effect, abort.signal)
        .catch((error) => {
          if (error instanceof StoreBlockedError) blocked();
        })
        .finally(() => {
          running.delete(effect.lane);
          void poke();
        });
      running.set(effect.lane, { effect, abort, done });
    }
  };

  /** The host back: the upload stops at once, and needs nothing stored. */
  const abortHeld = (): void => {
    if (presence.get("hostReachable")) running.get("upload")?.abort.abort();
  };

  /** A withdrawn take, a lost lease: the upload stops at once. */
  const abortStale = (stored: Stored): void => {
    abortHeld();
    const upload = running.get("upload");
    if (upload?.effect.kind !== "upload") return;
    const { frozen } = upload.effect.attempt;
    const key = withdrawalKey(stored.guest, frozen.takeIndex);
    if (!leader || stored.withdrawals.has(key)) upload.abort.abort();
  };

  /** False when the folder cannot be listed just now. */
  const prune = async (
    stored: Stored,
    listed: FileFact[],
  ): Promise<boolean> => {
    const ended = stored.attempts.filter((a) => a.terminalAtMs !== null);
    const probes = await probeAttempts(deps, ended, listed);
    const gone = [...probes]
      .filter(([, probe]) => localCopyOf(probe) === "absent")
      .map(([hash]) => hash);
    const takes = await takesOnDisk(
      deps.sink,
      deps.sessionId,
      deps.participantId,
    ).catch(() => null);
    if (!takes) return false;
    await store.prune(clock.now(), {
      guest: stored.guest,
      gone: new Set(gone),
      takes: new Set(takes.map((take) => withdrawalKey(stored.guest, take))),
    });
    return true;
  };

  /** Only the sending tab writes, so waiting tabs read one consistent view. */
  const share = async (guest: string): Promise<SendingStatus> => {
    if (!sending) return (await store.status(guest)) ?? SILENT;
    const status = memory.status();
    const text = JSON.stringify(status);
    if (text !== written) {
      await store.putStatus(guest, status);
      written = text;
      channel?.post();
    }
    return status;
  };

  const emit = (next: InboxSnapshot): void => {
    if (stopped() || JSON.stringify(next) === JSON.stringify(latest())) return;
    publish(next);
    if (leader) channel?.post();
  };

  const viewTimes = (status: SendingStatus): number[] =>
    [
      status.silentSince,
      ...Object.values(status.items).flatMap((item) => [
        item.silentSince,
        item.putFailingSince,
      ]),
    ]
      .filter((since) => typeof since === "number")
      .map((since) => since + UNREACHABLE_AFTER_MS)
      .filter((at) => at > clock.now());

  const arm = (times: (number | null | undefined)[]): void => {
    clock.clearTimeout(timer);
    timer = null;
    if (stopped()) return;
    /* A heartbeat, so a change no signal announced is still picked up. */
    times.push(clock.now() + MAX_WAIT_MS);
    const soonest = Math.min(...times.filter((at) => typeof at === "number"));
    const delay = Math.min(MAX_WAIT_MS, Math.max(0, soonest - clock.now()));
    timer = clock.setTimeout(() => void poke(), delay);
  };

  const pass = async (): Promise<void> => {
    if (stopped()) return;
    const times: (number | null | undefined)[] = [];
    try {
      const page = await presence.read();
      /* Shown in another tab, or the room left: nothing waited for stays put. */
      const arrived = seen && !seen.visible && page.visible;
      const left = seen?.hostReachable && !page.hostReachable;
      if ((arrived && !deps.visible.get()) || left) wake.request();
      seen = page;
      /* Before the database is read: a blocked one must not keep a hold off. */
      abortHeld();
      let stored = await readStored(deps);
      if (leader && !sending) {
        memory.adopt(await store.status(stored.guest));
        sending = true;
      }
      /* Before the files are read: a slow folder must not delay a Withdraw. */
      abortStale(stored);
      const listed = await readFiles(deps, hashed);
      if (listed) files = listed;
      if (leader && !pruned && listed) {
        pruned = await prune(stored, listed);
        stored = await readStored(deps);
      }
      const { tryNowSeq } = stored.requests;
      if (tried !== null && tryNowSeq !== tried) tryNow.request();
      tried = tryNowSeq;
      wake.check();
      tryNow.check();
      const current = stored.attempts.filter(
        (a) => stored.current.get(a.frozen.segmentKey) === a.headerHash,
      );
      const probes = await probeAttempts(deps, current, files);
      copies = new Map(
        [...probes].map(([hash, probe]) => [hash, localCopyOf(probe)]),
      );
      for (const file of files) {
        const mine = memory.items.get(`file:${file.source.wavPath}`);
        if (mine) mine.spent = memory.unusable.has(file.version);
      }
      if (stopped()) return;
      const planned = plan({
        ...stored,
        files,
        probes,
        nowMs: clock.now(),
        leader: sending,
        ...page,
        schedule: memory.item,
        silent:
          memory.broker.silentSince === null
            ? null
            : {
                probeAt: memory.broker.probeAt,
                after: memory.broker.after,
                controlBusy: running.has("control"),
                uploadBusy: running.has("upload"),
              },
      });
      abortStale(stored);
      if (blockedAt && !isDue(blockedAt, clock.now())) {
        times.push(blockedAt.at);
      } else launch(planned);
      const status = await share(stored.guest);
      emit({
        items: itemsOf({
          ...stored,
          files,
          probes,
          status,
          nowMs: clock.now(),
          online: deps.online.get(),
          offlineSince,
          hostReachable: page.hostReachable,
        }),
        needsAcceptance: needsAcceptance(stored.links),
        leader,
        blocked: false,
        /* Not this tab's own flag, which may have changed during the pass. */
        heldElsewhere:
          linkInForce(stored.links) !== null &&
          presence.elsewhere("hostReachable"),
      });
      blockedStep = 0;
      for (const wait of planned.waits) {
        if ("at" in wait) times.push(wait.at);
      }
      times.push(...viewTimes(status));
    } catch {
      blocked();
      times.push(blockedAt?.at);
      const before = latest();
      emit({
        ...before,
        blocked: true,
        /* Nothing was read about the other tabs, so nothing is said of them. */
        heldElsewhere: false,
        items: blockedItems(
          before.items,
          copies,
          presence.get("hostReachable"),
        ),
      });
    }
    times.push(wake.pendingAt(), tryNow.pendingAt());
    arm(times);
  };

  /** Resolves once a pass that began after this call has finished. */
  function poke(): Promise<void> {
    /* A stopped loop would finish at once and leave `passing` set for ever. */
    if (stopped()) return Promise.resolve();
    dirty = true;
    passing ??= (async () => {
      while (dirty && !stopped()) {
        dirty = false;
        await pass();
      }
      passing = null;
    })();
    return passing;
  }

  const lead = (): void => {
    if (!deps.locks) {
      leader = true;
      return;
    }
    const { signal } = lifetime;
    const name = `sharecut-guest-inbox:${deps.sessionId}:${deps.participantId}`;
    deps.locks
      .request(name, { signal }, async () => {
        /* Granted after `stop()`: the abort it would wait for has gone by. */
        if (signal.aborted) return;
        leader = true;
        written = null;
        const released = new Promise((resolve) =>
          signal.addEventListener("abort", resolve, { once: true }),
        );
        void poke();
        await released;
      })
      .catch(() => undefined);
  };

  const watch = (signal: Signal, changed: () => void): void => {
    detach.push(
      signal.subscribe(() => {
        changed();
        void poke();
      }),
    );
  };

  return {
    start(): Promise<void> {
      watch(deps.online, () => {
        if (deps.online.get()) {
          offlineSince = null;
          wake.request();
        } else offlineSince ??= clock.now();
      });
      watch(deps.visible, () => {
        if (deps.visible.get()) wake.request();
      });
      watch(deps.capturing, () => {});
      watch(deps.hostReachable, abortHeld);
      detach.push(
        deps.filesChanged.subscribe(() => {
          hashed.clear();
          memory.filesChanged();
          void poke();
        }),
      );
      if (channel) detach.push(channel.listen(() => void poke()));
      lead();
      return poke();
    },

    stop(): void {
      lifetime.abort();
      leader = false;
      presence.stop();
      for (const { abort } of running.values()) abort.abort();
      clock.clearTimeout(timer);
      for (const undo of detach.splice(0)) undo();
      channel?.close();
    },

    poke,

    /** Tells the other tabs that the stored records changed. */
    announce: (): void => channel?.post(),

    /** Waits for running work and starts none. */
    async whenIdle(): Promise<void> {
      while (passing || running.size) {
        await Promise.all([
          passing,
          ...[...running.values()].map((lane) => lane.done),
        ]);
      }
    },
  };
}

export type Loop = ReturnType<typeof createLoop>;
