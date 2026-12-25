/**
 * Carries out one planned effect and notes when it may run again. Each error
 * belongs to its item; only a blocked database is passed up.
 */

import { createKeeperReclaimTracker } from "../keeper/reclaim";
import type { Auth, InboxBroker, Reply, WithdrawReply } from "./broker";
import { capTokenFor, takeRefFor } from "./keys";
import type { ItemMemory, Memory } from "./memory";
import { attemptItem, type Effect } from "./plan";
import { REASON_CLASS } from "./policy";
import type { InboxDeps } from "./ports";
import { prepareAttempt, segmentKeyFor, UnusableSourceError } from "./prepare";
import type { PageFact } from "./presence";
import type { Attempt, LinkRecord } from "./records";
import { type Call, stateRank } from "./reduce";
import { releaseSaved } from "./release";
import { isDue } from "./schedule";
import { type Answered, driveAttempt, type SendResult } from "./send";
import { readWav } from "./source";
import { fromHex, PCM_PART_BYTES, TAG_LEN, toHex } from "./wire";

const QUICK_PART_MS = 20_000;

export type EffectContext = {
  deps: InboxDeps;
  memory: Memory;
  leading: () => boolean;
  /** What any tab of this guest sees. */
  page: (fact: PageFact) => boolean;
  /** A record changed: plan and publish again. */
  changed: () => void;
  /** Content keys of files hashed to learn their key, by file version. */
  hashed: Map<string, string>;
};

function authFor(link: LinkRecord): Auth {
  return {
    capabilityId: fromHex(link.capabilityId),
    capToken: capTokenFor(link.linkSecret),
  };
}

function landedCount(attempt: Attempt | "lost"): number {
  const state = attempt === "lost" ? null : attempt.last?.state;
  return state?.kind === "uploading"
    ? state.parts.length + (state.manifestStaged ? 1 : 0)
    : 0;
}

/** Waiting on the host, or half sent: asked often. Anything else, seldom. */
function waiting(attempt: Attempt | "lost"): boolean {
  if (attempt === "lost" || attempt.ended) return false;
  const kind = attempt.last?.state?.kind;
  return (
    kind === "staged" ||
    kind === "picked_up" ||
    kind === "needs_review" ||
    kind === "uploading"
  );
}

export function createEffects(context: EffectContext) {
  const { deps, memory, changed } = context;
  const { clock, store } = deps;
  const tracker = createKeeperReclaimTracker();

  /**
   * Notes, for one item, whether each call was answered. A call that was
   * aborted here says nothing about the broker.
   */
  const noting = (mine: ItemMemory, signal: AbortSignal): InboxBroker => {
    function note<R extends Reply<unknown> | WithdrawReply>(reply: R): R {
      if (reply.kind === "unreachable" && signal.aborted) return reply;
      memory.heard([reply]);
      if (reply.kind !== "unreachable") mine.silentSince = null;
      else mine.silentSince ??= clock.now();
      return reply;
    }
    return {
      intent: async (...args) => note(await deps.broker.intent(...args)),
      presign: async (...args) => note(await deps.broker.presign(...args)),
      complete: async (...args) => note(await deps.broker.complete(...args)),
      withdraw: async (...args) => note(await deps.broker.withdraw(...args)),
      status: async (...args) => (await deps.broker.status(...args)).map(note),
      /* Only `openLink` asks for keys, before any upload. */
      keys: (...args) => deps.broker.keys(...args),
      put: async (...args) => {
        const started = clock.now();
        const result = await deps.broker.put(...args);
        if (result === "failed") {
          if (!signal.aborted) {
            mine.putFailingSince ??= clock.now();
            memory.slowUplink = true;
          }
        } else if (result !== "expired") mine.putFailingSince = null;
        /* At this rate three parts fit in the short limit. */
        if (
          result === "stored" &&
          args[1].length === PCM_PART_BYTES + TAG_LEN &&
          clock.now() - started <= QUICK_PART_MS
        ) {
          memory.slowUplink = false;
        }
        return result;
      },
    };
  };

  const commit = async <T>(
    link: LinkRecord,
    headerHash: string,
    reply: Answered<T>,
    call: Call,
    sent: number,
  ): Promise<Attempt | "lost"> => {
    const next = await store.commit(headerHash, {
      type: "reply",
      reply,
      call,
      sent,
      linkSecret: link.linkSecret,
      atMs: clock.now(),
    });
    changed();
    return next;
  };

  const settleUpload = async (
    hash: string,
    mine: ItemMemory,
    result: SendResult,
  ): Promise<void> => {
    const stored = await store.get(hash);
    const landed = landedCount(stored);
    const progressed = landed > mine.landed;
    if (progressed) mine.step = 0;
    mine.landed = landed;
    if (result.kind === "held") return;
    /* The stored refusal holds, whichever of a run's replies arrived first. */
    const refused =
      result.kind === "refused"
        ? (stored !== "lost" && stored.refused) || result.refused
        : null;
    /* A pause that follows anything else starts at its first delay. */
    const paused =
      refused !== null && REASON_CLASS[refused.reason] === "paused";
    if (progressed || !paused) mine.pausedStep = 0;
    if (result.kind === "unreachable") {
      mine.retryAt = memory.later(
        "unreachable",
        mine.step++,
        result.retryAfterMs,
      );
      return;
    }
    if (result.kind === "backoff" || result.kind === "missing") {
      mine.retryAt = memory.later("temporary", mine.step++);
    }
    if (result.kind === "staged") {
      mine.pollStep = 0;
      mine.pollAt = memory.later("poll", 0);
    }
    if (!refused) return;
    const reason = REASON_CLASS[refused.reason];
    if (reason === "ended") return;
    mine.stuck = reason === "stuck";
    if (reason === "paused") {
      mine.retryAt = memory.later(reason, mine.pausedStep++);
    } else if (reason !== "stuck") {
      mine.retryAt = memory.later(reason, mine.step++);
    }
  };

  /** True when something outside this item stopped the run. */
  const upload = async (
    effect: Effect & { kind: "upload" },
    signal: AbortSignal,
  ): Promise<boolean> => {
    const hash = effect.attempt.headerHash;
    const mine = memory.item(effect.item);
    const result = await driveAttempt(
      {
        broker: noting(mine, signal),
        sink: deps.sink,
        capturing: () => context.page("capturing"),
        slowUplink: () => memory.slowUplink,
        hostReachable: () => context.page("hostReachable"),
        leading: context.leading,
        get: (headerHash) => store.get(headerHash),
        stamp: () => store.stamp(effect.link.key),
        commit: (headerHash, reply, call, sent) =>
          commit(effect.link, headerHash, reply, call, sent),
        sourceChanged: async (headerHash) => {
          await store.commit(headerHash, {
            type: "source_changed",
            atMs: clock.now(),
          });
          changed();
        },
        stored: (_, seq) => {
          mine.parts.add(seq);
          changed();
        },
      },
      authFor(effect.link),
      hash,
      signal,
    );
    await settleUpload(hash, mine, result);
    return result.kind === "held";
  };

  /** Asks about attempts of one link and stores every readable answer. */
  const ask = async (
    link: LinkRecord,
    attempts: readonly Attempt[],
    signal: AbortSignal,
  ): Promise<boolean[]> => {
    const sent = await store.stamp(link.key);
    const replies = await deps.broker.status(
      authFor(link),
      attempts.map((a) => a.frozen.header),
      signal,
    );
    memory.heard(
      replies.length ? replies : [{ kind: "unreachable", retryAfterMs: null }],
    );
    const settled: boolean[] = [];
    for (const [at, attempt] of attempts.entries()) {
      const mine = memory.item(attemptItem(attempt.headerHash));
      const reply = replies[at];
      if (!reply || reply.kind === "unreachable") {
        mine.silentSince ??= clock.now();
        mine.pausedStep = 0;
        mine.pollAt = memory.later(
          "unreachable",
          mine.step++,
          reply?.retryAfterMs ?? null,
        );
        settled.push(false);
        continue;
      }
      mine.silentSince = null;
      mine.step = 0;
      const before = attempt.last?.state?.kind;
      const next = await commit(
        link,
        attempt.headerHash,
        reply,
        "status",
        sent,
      );
      /* Whatever only Try now could help with is over. */
      if (next !== "lost" && !next.refused) mine.stuck = false;
      if (next !== "lost" && next.last?.state?.kind !== before) {
        mine.pollStep = 0;
      }
      mine.pollAt = waiting(next)
        ? memory.later("poll", mine.pollStep++)
        : memory.later("slowPoll", 0);
      const state = next === "lost" ? null : (next.last?.state ?? null);
      settled.push(
        next === "lost" ||
          next.proven ||
          state === null ||
          state.kind === "closed",
      );
    }
    return settled;
  };

  /** Confirmed once a status shows nothing of the take can still be sent. */
  const withdraw = async (
    effect: Effect & { kind: "withdraw" },
    signal: AbortSignal,
  ): Promise<void> => {
    const { link, attempts, key } = effect;
    const takeIndex = Number(key.slice(key.lastIndexOf("/") + 1));
    const mine = memory.item(effect.item);
    const reply = await noting(mine, signal).withdraw(
      authFor(link),
      takeRefFor(link.linkSecret, link.sessionId, takeIndex),
      signal,
    );
    const settled =
      reply.kind === "ok" &&
      (!attempts.length || (await ask(link, attempts, signal)).every(Boolean));
    if (!settled) {
      mine.retryAt = memory.later(
        "withdraw",
        mine.step++,
        reply.kind === "unreachable" ? reply.retryAfterMs : null,
      );
      return;
    }
    await store.confirmWithdrawal(key, link.key);
    for (const attempt of attempts) {
      await store.commit(attempt.headerHash, {
        type: "withdraw_confirmed",
        atMs: clock.now(),
      });
    }
    changed();
  };

  const prepare = async (
    effect: Effect & { kind: "prepare" },
  ): Promise<void> => {
    const { file, link, replaces } = effect;
    const { source, version } = file;
    const mine = memory.item(effect.item);
    const retry = () => {
      mine.retryAt = memory.later("temporary", mine.step++);
    };
    if (source.unreadable) {
      retry();
      return;
    }
    if (file.segmentKey === null) {
      /* Only learns which content this is; the next plan decides. */
      const blob = await readWav(deps.sink, source.wavPath);
      if (!blob) {
        retry();
        return;
      }
      const { fileSha256 } = await deps.digest(blob);
      context.hashed.set(
        version,
        segmentKeyFor(deps, source, toHex(fileSha256)),
      );
      return;
    }
    try {
      const made = await prepareAttempt(
        {
          sink: deps.sink,
          digest: deps.digest,
          store,
          random: deps.random,
          inputDevice: deps.inputDevice(),
          now: () => clock.now(),
        },
        link,
        source,
        replaces,
      );
      memory.carried.delete(source.wavPath);
      if (made === "absent" || !made.won) retry();
      else mine.step = 0;
    } catch (error) {
      if (!(error instanceof UnusableSourceError)) throw error;
      mine.spent = true;
      memory.carried.delete(source.wavPath);
      memory.unusable.set(version, {
        wavPath: source.wavPath,
        segmentKey: file.segmentKey,
        takeIndex: source.takeIndex,
        segmentIndex: source.segmentIndex,
        kind: source.kind,
        wavByteLength: file.size,
      });
    }
  };

  const release = async (
    effect: Effect & { kind: "release" },
  ): Promise<void> => {
    const mine = memory.item(effect.item);
    const result = await releaseSaved(
      deps.sink,
      effect.attempt,
      effect.link,
      tracker,
      () => context.page("capturing"),
    );
    if (result === "held" || result === "failed") {
      mine.retryAt = memory.later("temporary", mine.step++);
    } else if (result !== "reclaimed") mine.spent = true;
  };

  const discard = async (
    effect: Effect & { kind: "discard" },
  ): Promise<void> => {
    await store.commit(effect.attempt.headerHash, {
      type: effect.replaced ? "source_changed" : "source_gone",
      atMs: clock.now(),
    });
    changed();
  };

  /** Only ever moves forward, so a run that leaves it as it was did nothing. */
  const progressOf = async (effect: Effect): Promise<string> => {
    if (effect.kind === "prepare") {
      const { segmentKey, version } = effect.file;
      const held = (await store.currents()).get(segmentKey ?? "");
      return `${held} ${context.hashed.has(version)}`;
    }
    if (effect.kind === "status" || effect.kind === "withdraw") return "";
    const attempt = await store.get(effect.attempt.headerHash);
    if (attempt === "lost") return "lost";
    return [
      stateRank(attempt.last?.state ?? null, attempt.proven),
      landedCount(attempt),
      attempt.ended !== null,
      attempt.sealing === null,
    ].join();
  };

  /**
   * Whatever the reply was: a run that made no progress and set no time waits
   * before the plan may choose it again. Polls and withdrawals always set one.
   */
  const paced = async (
    effect: Effect,
    run: () => Promise<boolean>,
  ): Promise<void> => {
    const before = await progressOf(effect);
    if (await run()) return;
    const mine = memory.item(effect.item);
    if ((await progressOf(effect)) !== before) {
      mine.stalls = 0;
      return;
    }
    const timed = mine.spent || mine.stuck || !isDue(mine.retryAt, clock.now());
    if (!timed) mine.retryAt = memory.later("stalled", mine.stalls++);
  };

  return async (effect: Effect, signal: AbortSignal): Promise<void> => {
    try {
      switch (effect.kind) {
        case "upload":
          await paced(effect, () => upload(effect, signal));
          break;
        case "status":
          await ask(effect.link, effect.attempts, signal);
          break;
        case "withdraw":
          await withdraw(effect, signal);
          break;
        case "prepare":
          await paced(effect, () => prepare(effect).then(() => false));
          break;
        case "release":
          await paced(effect, () => release(effect).then(() => false));
          break;
        case "discard":
          await paced(effect, () => discard(effect).then(() => false));
          break;
      }
    } catch (error) {
      const mine = memory.item(effect.item);
      mine.pausedStep = 0;
      const next = memory.later("temporary", mine.step++);
      mine.retryAt = next;
      if (effect.kind === "status") {
        for (const attempt of effect.attempts) {
          memory.item(attemptItem(attempt.headerHash)).pollAt = next;
        }
      }
      throw error;
    }
  };
}
