/**
 * The only code that decides what happens next. Pure. Every attempt, file,
 * withdrawal and link gets exactly one answer: run it, wait until a time, wait
 * for a named event, or done. "Nothing" is not an answer, so a missing timer
 * cannot be written.
 */

import { guestOf, withdrawalKey } from "./attemptStore";
import type { Attempt, LinkRecord, Withdrawal } from "./records";
import { pastUploading } from "./reduce";
import { mayReplace } from "./renewal";
import { type Deadline, isDue } from "./schedule";
import { type FileFact, type FileProbe, localCopyOf } from "./source";

export type PlanEvent =
  | "host_away"
  | "capture_end"
  | "visible"
  | "online"
  | "link_accepted"
  | "files_changed"
  | "try_now"
  | "lease";

export type Effect = { item: string; link: LinkRecord } & (
  | {
      lane: "control";
      kind: "withdraw";
      key: string;
      attempts: Attempt[];
    }
  | { lane: "control"; kind: "status"; attempts: Attempt[] }
  | { lane: "upload"; kind: "upload"; attempt: Attempt }
  | {
      lane: "prepare";
      kind: "prepare";
      file: FileFact;
      replaces: string | null;
    }
  | { lane: "release"; kind: "release"; attempt: Attempt }
  /** Drops the key of an upload whose bytes can no longer be read. */
  | { lane: "release"; kind: "discard"; attempt: Attempt; replaced: boolean }
);
export type Lane = Effect["lane"];

export type Wait = { item: string } & (
  | { at: number }
  | { on: readonly [PlanEvent, ...PlanEvent[]] }
  | { done: true }
);

export type Plan = { run: Effect[]; waits: Wait[] };

/** What the loop remembers about one item of this page. */
export type Schedule = {
  retryAt: Deadline | null;
  pollAt: Deadline | null;
  /** Nothing but Try now helps. */
  stuck: boolean;
  /** Cannot work until the files change. */
  spent: boolean;
};

export type World = {
  nowMs: number;
  leader: boolean;
  visible: boolean;
  capturing: boolean;
  hostReachable: boolean;
  links: readonly LinkRecord[];
  linkInForce: LinkRecord | null;
  /** Takes with a record that cannot be read. */
  lost: ReadonlySet<string>;
  /** Every attempt of this guest, current or not. */
  attempts: readonly Attempt[];
  /** Segment key to the header hash in force. */
  current: ReadonlyMap<string, string>;
  files: readonly FileFact[];
  withdrawals: ReadonlyMap<string, Withdrawal>;
  restarts: ReadonlySet<string>;
  probes: ReadonlyMap<string, FileProbe>;
  guest: string;
  schedule(item: string): Schedule;
  /** Set while the broker is silent: one call at a time, taking turns. */
  silent: {
    probeAt: Deadline | null;
    after: string;
    controlBusy: boolean;
    uploadBusy: boolean;
  } | null;
};

export const attemptItem = (hash: string): string => `attempt:${hash}`;
export const fileItem = (wavPath: string): string => `file:${wavPath}`;
export const withdrawItem = (key: string, linkKey: string): string =>
  `withdraw:${key}:${linkKey}`;

type Answer = { effect: Effect } | Wait;

const done = (item: string): Wait => ({ item, done: true });
const on = (item: string, event: PlanEvent): Wait => ({ item, on: [event] });

/** The wait for `deadline`, or null when it is due. An overdue time runs. */
function until(
  item: string,
  wait: Deadline | null,
  nowMs: number,
): Wait | null {
  return wait === null || isDue(wait, nowMs) ? null : { item, at: wait.at };
}

function run(world: World, effect: Effect): Answer {
  const retry = until(
    effect.item,
    world.schedule(effect.item).retryAt,
    world.nowMs,
  );
  if (retry) return retry;
  return world.leader ? { effect } : on(effect.item, "lease");
}

function poll(world: World, attempt: Attempt, link: LinkRecord): Answer {
  const item = attemptItem(attempt.headerHash);
  if (!world.visible) return on(item, "visible");
  const wait = until(item, world.schedule(item).pollAt, world.nowMs);
  if (wait) return wait;
  if (!world.leader) return on(item, "lease");
  return {
    effect: {
      lane: "control",
      kind: "status",
      item,
      link,
      attempts: [attempt],
    },
  };
}

function release(world: World, attempt: Attempt, link: LinkRecord): Answer {
  const item = attemptItem(attempt.headerHash);
  const present = world.probes.get(attempt.headerHash) === "present";
  if (attempt.frozen.kind !== "keeper" || !present) return done(item);
  if (world.schedule(item).spent) return on(item, "files_changed");
  if (world.capturing) return on(item, "capture_end");
  return run(world, { lane: "release", kind: "release", item, link, attempt });
}

function answerAttempt(world: World, attempt: Attempt): Answer {
  const item = attemptItem(attempt.headerHash);
  const { frozen } = attempt;
  const link = world.links.find((l) => l.key === frozen.linkKey);
  if (world.current.get(frozen.segmentKey) !== attempt.headerHash || !link) {
    return done(item);
  }
  if (attempt.proven) return release(world, attempt, link);
  const state = attempt.last?.state ?? null;
  const reserved = state !== null;
  const withdrawn = world.withdrawals.get(
    withdrawalKey(world.guest, frozen.takeIndex),
  );
  if (withdrawn) {
    if (!withdrawn.confirmed.includes(frozen.linkKey) || !reserved) {
      return done(item);
    }
    return poll(world, attempt, link);
  }
  if (pastUploading(state) || attempt.ended) return poll(world, attempt, link);
  const probe = world.probes.get(attempt.headerHash) ?? "unknown";
  const replaced = probe === "replaced";
  const gone =
    replaced || probe === "reclaimed" || (probe === "absent" && !reserved);
  if (attempt.sealing && gone) {
    return run(world, {
      lane: "release",
      kind: "discard",
      item,
      link,
      attempt,
      replaced,
    });
  }
  if (probe === "reclaimed" && !reserved && attempt.last) return done(item);
  const unsendable = !attempt.sealing || localCopyOf(probe) === "absent";
  if (unsendable) return poll(world, attempt, link);
  if (world.hostReachable) {
    return reserved ? poll(world, attempt, link) : on(item, "host_away");
  }
  if (world.schedule(item).stuck) return on(item, "try_now");
  return run(world, {
    lane: "upload",
    kind: "upload",
    item,
    link,
    attempt,
  });
}

/**
 * A file that already has an attempt is hashed to tell whether it is still that
 * one. It writes nothing, so every tab does it, whatever else is going on.
 */
function identify(world: World, file: FileFact): Answer | null {
  if (file.segmentKey !== null || file.gone) return null;
  const known = world.attempts.find(
    (a) =>
      a.frozen.wavPath === file.source.wavPath &&
      world.current.get(a.frozen.segmentKey) === a.headerHash,
  );
  const link = world.links.find((l) => l.key === known?.frozen.linkKey);
  if (!link) return null;
  const item = fileItem(file.source.wavPath);
  const retry = until(item, world.schedule(item).retryAt, world.nowMs);
  if (retry) return retry;
  const lane = "prepare";
  return {
    effect: { lane, kind: lane, item, link, file, replaces: null },
  };
}

function answerFile(world: World, file: FileFact): Answer {
  const telling = identify(world, file);
  if (telling) return telling;
  const item = fileItem(file.source.wavPath);
  if (
    file.gone ||
    world.withdrawals.has(withdrawalKey(world.guest, file.source.takeIndex))
  ) {
    return done(item);
  }
  const held = file.segmentKey ? world.current.get(file.segmentKey) : undefined;
  const link = world.linkInForce;
  if (held) {
    const attempt = world.attempts.find((a) => a.headerHash === held);
    const replace =
      !attempt ||
      (link !== null &&
        mayReplace(attempt, link.key, world.restarts.has(held)));
    if (!replace) return done(item);
  }
  if (world.schedule(item).spent) return on(item, "files_changed");
  if (!link) return on(item, "link_accepted");
  if (world.hostReachable) return on(item, "host_away");
  return run(world, {
    lane: "prepare",
    kind: "prepare",
    item,
    link,
    file,
    replaces: held ?? null,
  });
}

/**
 * One answer for each link that may have carried a withdrawn take: those with
 * an attempt of it, and, when a record cannot be read, every accepted one.
 */
function answerWithdrawal(world: World, withdrawal: Withdrawal): Answer[] {
  const { key, confirmed } = withdrawal;
  const byLink = new Map<string, Attempt[]>();
  for (const attempt of world.attempts) {
    const { segmentKey, takeIndex, linkKey } = attempt.frozen;
    if (withdrawalKey(guestOf(segmentKey), takeIndex) !== key) continue;
    byLink.set(linkKey, [...(byLink.get(linkKey) ?? []), attempt]);
  }
  if (world.lost.has(key)) {
    for (const link of world.links) {
      if (link.accepted && !byLink.has(link.key)) byLink.set(link.key, []);
    }
  }
  if (!byLink.size) return [done(`withdraw:${key}`)];
  return [...byLink].map(([linkKey, attempts]) => {
    const item = withdrawItem(key, linkKey);
    const link = world.links.find((l) => l.key === linkKey);
    if (confirmed.includes(linkKey) || !link) return done(item);
    return run(world, {
      lane: "control",
      kind: "withdraw",
      item,
      link,
      key,
      attempts,
    });
  });
}

/**
 * While the broker is silent only one call goes out, to the next item. A
 * withdrawal goes first and never waits for an upload.
 */
function takeTurns(world: World, plan: Plan): Plan {
  const { silent, nowMs } = world;
  if (!silent) return plan;
  const calls: Effect[] = plan.run.filter(
    (effect) => effect.lane === "control" || effect.lane === "upload",
  );
  const waiting = !isDue(silent.probeAt, nowMs);
  const withdrawals = calls.filter((effect) => effect.kind === "withdraw");
  const others = silent.uploadBusy ? [] : calls;
  const eligible = withdrawals.length ? withdrawals : others;
  const ordered = [...eligible].sort((a, b) => (a.item < b.item ? -1 : 1));
  const chosen =
    waiting || silent.controlBusy
      ? undefined
      : (ordered.find((effect) => effect.item > silent.after) ?? ordered[0]);
  const at = waiting && silent.probeAt ? silent.probeAt.at : nowMs + 60_000;
  return {
    run: plan.run.filter(
      (effect) => effect === chosen || !calls.includes(effect),
    ),
    waits: [
      ...plan.waits,
      ...calls
        .filter((effect) => effect !== chosen)
        .map((effect) => ({ item: effect.item, at })),
    ],
  };
}

/** Status of one link goes out as one call. */
function batched(effects: readonly Effect[]): Effect[] {
  const out: Effect[] = [];
  const polls = new Map<string, Attempt[]>();
  for (const effect of effects) {
    if (effect.kind !== "status") {
      out.push(effect);
      continue;
    }
    const held = polls.get(effect.link.key);
    if (held) {
      held.push(...effect.attempts);
      continue;
    }
    const attempts = [...effect.attempts];
    polls.set(effect.link.key, attempts);
    const { item, link } = effect;
    out.push({ item, link, lane: "control", kind: "status", attempts });
  }
  return out;
}

function inOrder(a: Attempt, b: Attempt): number {
  return (
    a.frozen.takeIndex - b.frozen.takeIndex ||
    a.frozen.segmentIndex - b.frozen.segmentIndex
  );
}

export function plan(world: World): Plan {
  const answers: Answer[] = [
    ...[...world.withdrawals.values()].flatMap((w) =>
      answerWithdrawal(world, w),
    ),
    ...[...world.attempts].sort(inOrder).map((a) => answerAttempt(world, a)),
    ...world.files.map((file) => answerFile(world, file)),
    ...world.links.map((link) =>
      link.accepted
        ? done(`link:${link.key}`)
        : on(`link:${link.key}`, "link_accepted"),
    ),
  ];
  const planned: Plan = {
    run: answers.flatMap((answer) =>
      "effect" in answer ? [answer.effect] : [],
    ),
    waits: answers.flatMap((answer) => ("effect" in answer ? [] : [answer])),
  };
  const turns = takeTurns(world, planned);
  return { run: batched(turns.run), waits: turns.waits };
}
