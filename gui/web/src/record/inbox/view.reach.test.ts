/**
 * Every row of every record one upload can leave behind, held to what the
 * broker last said. `reach` walks the broker's rules and the reducer for the
 * records; the rules a row must keep are below and read no code of the view.
 */

import { beforeAll, describe, expect, it } from "vitest";
import {
  BLAMES,
  claim,
  finalPhase,
  goesOn,
  sendsAgain,
} from "../../test/inbox/claims";
import {
  afterAsking,
  GUEST,
  LINK,
  NOW,
  type Record_,
  reachable,
  SEGMENT,
} from "../../test/inbox/reach";
import { linkAfter } from "../../test/inbox/stamps";
import { createMemory } from "./memory";
import { REASON_CLASS, type Refused } from "./policy";
import {
  COPY_EXPIRED_KEPT,
  COPY_SAVED,
  COPY_UPLOADING,
  COPY_WAITING_HOST,
  COPY_WAITING_PICKUP,
  COPY_WITHDRAWN,
  HINT_ASK_HOST,
  HINT_NEW_LINK,
  HINT_NO_COPY,
  HINT_STUCK,
  HINT_STUCK_ASK,
} from "./receipt";
import type { Attempt, ItemStatus, SendingStatus, Withdrawal } from "./records";
import { pastUploading } from "./reduce";
import { mayReplace } from "./renewal";
import { type FileFact, type FileProbe, localCopyOf } from "./source";
import { blockedItems, type InboxItem, itemsOf, type ViewWorld } from "./view";

const NEWER = {
  ...LINK,
  key: `${GUEST}/cap2/keys`,
  accepted: { atMs: 2, textSha256: "" },
};
const TAKE = `${GUEST}/0`;
const NETS = ["heard", "silent", "offline"] as const;
const PROBES: readonly FileProbe[] = [
  "present",
  "unknown",
  "absent",
  "reclaimed",
  "replaced",
];

type Case = {
  record: Record_;
  probe: FileProbe;
  hostReachable: boolean;
  /** A newer link than the one it was sent under is in force. */
  newer: boolean;
  /** Send again was asked for and nothing came of it yet. */
  restart: boolean;
  /** This device found that the file cannot be made into an upload. */
  unusable: boolean;
  putFailing: boolean;
};

const inForce = (c: Case) => (c.newer ? NEWER.key : LINK.key);
const gone = (c: Case) => c.probe !== "present" && c.probe !== "unknown";
const stateOf = (c: Case) => c.record.attempt.last?.state ?? null;
/** Not past Uploading and not ended: the client may still work on it. */
const unfinished = ({ attempt }: Record_) =>
  !pastUploading(attempt.last?.state ?? null) && !attempt.ended;

function cases(records: readonly Record_[]): Case[] {
  const out: Case[] = [];
  for (const record of records)
    for (const probe of PROBES)
      for (const hostReachable of [false, true])
        for (const newer of [false, true]) {
          const c = { record, probe, hostReachable, newer };
          const plain = { restart: false, unusable: false, putFailing: false };
          out.push({ ...c, ...plain });
          const { attempt, withdrawal } = record;
          if (withdrawal !== "none" || gone({ ...c, ...plain })) continue;
          const may = (restart: boolean) =>
            mayReplace(attempt, newer ? NEWER.key : LINK.key, restart);
          /* Send again is only ever asked of a row that offered it. */
          if (may(true) && !unfinished(record)) {
            out.push({ ...c, ...plain, restart: true });
          }
          /* Only making a new attempt can find a file unusable. */
          for (const restart of [false, true]) {
            if (may(restart))
              out.push({ ...c, ...plain, restart, unusable: true });
          }
          if (attempt.sealing && attempt.last?.state?.kind === "uploading") {
            out.push({ ...c, ...plain, putFailing: true });
          }
        }
  return out;
}

const SOURCE = {
  kind: "keeper" as const,
  takeIndex: 0,
  segmentIndex: 0,
  wavPath: "keeper.wav",
  joinOffsetMs: null,
};

function fileOf(probe: FileProbe): FileFact {
  const none = { source: SOURCE, segmentKey: null, size: 0, version: "" };
  if (probe === "absent" || probe === "reclaimed") {
    return { ...none, gone: true };
  }
  if (probe === "unknown") {
    return { ...none, source: { ...SOURCE, unreadable: true } };
  }
  const segmentKey = probe === "replaced" ? `${GUEST}/0/0/bb` : SEGMENT;
  return { source: SOURCE, segmentKey, size: 644, version: "v" };
}

/** The link as the answers to this upload left it. */
const heardOf = ({ record: { attempt } }: Case) =>
  attempt.last ? linkAfter(LINK, attempt.last) : LINK;

function worldOf(c: Case, net: (typeof NETS)[number]): ViewWorld {
  const { attempt, item, withdrawal } = c.record;
  const withdrawals = new Map<string, Withdrawal>();
  if (withdrawal !== "none") {
    const confirmed = withdrawal === "confirmed" ? [LINK.key] : [];
    withdrawals.set(TAKE, { key: TAKE, atMs: 1, confirmed });
  }
  const facts: ItemStatus = c.putFailing
    ? { ...item, putFailingSince: NOW - 60_000 }
    : item;
  const unusable = {
    segmentKey: SEGMENT,
    takeIndex: 0,
    segmentIndex: 0,
    kind: "keeper" as const,
    wavByteLength: 644,
  };
  return {
    nowMs: NOW,
    online: net !== "offline",
    offlineSince: net === "offline" ? NOW - 60_000 : null,
    hostReachable: c.hostReachable,
    guest: GUEST,
    links: c.newer ? [heardOf(c), NEWER] : [heardOf(c)],
    linkInForce: c.newer ? NEWER : LINK,
    attempts: [attempt],
    current: new Map([[SEGMENT, "h"]]),
    lost: new Set(),
    files: [fileOf(c.probe)],
    withdrawals,
    restarts: new Set(c.restart ? ["h"] : []),
    probes: new Map([["h", c.probe]]),
    status: {
      silentSince: net === "silent" ? NOW - 60_000 : null,
      answeredAtMs: NOW - 120_000,
      items: { h: facts },
      unusable: c.unusable ? { "keeper.wav": unusable } : {},
    },
  };
}

/** What a new sending tab takes over from what the last one stored. */
function reloaded(status: SendingStatus): SendingStatus {
  const memory = createMemory({ now: () => NOW } as never, () => 0);
  memory.adopt(status);
  return memory.status();
}

const rowOf = (world: ViewWorld) =>
  itemsOf(world).find((row) => row.attemptId !== null);

/* What is true, from what the broker said and what `plan` would do next. */

const lasting = (refused: Refused | null) =>
  refused !== null && REASON_CLASS[refused.reason] !== "temporary";

/** With the connection back and nothing else changed, the upload goes on. */
function canGoOn(c: Case): boolean {
  const { record } = c;
  if (record.withdrawal !== "none" || gone(c)) return false;
  const taken = (attempt: Attempt) =>
    !c.unusable && mayReplace(attempt, inForce(c), c.restart);
  /* Under the same link a new attempt is told what the last one was. */
  if (taken(record.attempt)) return c.newer || !lasting(record.told.fresh);
  if (!record.attempt.sealing || !unfinished(record)) return false;
  return !lasting(record.told.upload) || taken(afterAsking(record));
}

/** Pressing Send again starts an upload the broker would grant. */
function canSendAgain(c: Case): boolean {
  const { attempt, withdrawal, told } = c.record;
  return (
    withdrawal === "none" &&
    c.probe === "present" &&
    !c.hostReachable &&
    !c.unusable &&
    !c.restart &&
    !unfinished(c.record) &&
    mayReplace(attempt, inForce(c), true) &&
    (c.newer || told.fresh === null)
  );
}

/** The host holds it, or says it does with a proof that does not verify. */
function held(c: Case): boolean {
  const state = stateOf(c);
  return pastUploading(state) && state?.kind !== "closed";
}

function wrong(c: Case, row: InboxItem | undefined, heard: boolean): string[] {
  const { attempt, withdrawal, told, finals } = c.record;
  const state = stateOf(c);
  const out: string[] = [];
  const say = (bad: boolean, what: string) => {
    if (bad) out.push(what);
  };
  if (!row) {
    const elsewhere =
      c.hostReachable || c.probe === "reclaimed" || c.probe === "replaced";
    say(!elsewhere, "no row");
    return out;
  }
  const { phase, text, hint, offersRetry, offersLocalSave } = row.receipt;
  const goes = canGoOn(c);
  const again = canSendAgain(c);

  say(goesOn(row.receipt) && !goes, "says it goes on, and it cannot");
  const open = unfinished(c.record) && !c.hostReachable;
  say(goes && open && !goesOn(row.receipt), "stops for nothing");
  say(
    goesOn(row.receipt) && c.hostReachable,
    "goes on beside the direct route",
  );
  say(sendsAgain(row.receipt) && !again, "Send again that cannot work");
  say(offersRetry && !heard, "Send again while the broker is silent");
  say(again && !goes && !sendsAgain(row.receipt), "withholds a Send again");

  if (text === COPY_WAITING_HOST) {
    say(c.hostReachable, "waits for a host that is there");
    say(withdrawal !== "none", "waits for the host though withdrawn");
    say(finals.length > 0, "waits for a host that has refused for good");
    say(held(c) || attempt.proven, "waits for a host that has it");
    say(gone(c), "waits for the host with no copy");
    say(goes, "waits for the host though it goes on without");
  }
  say((text === COPY_SAVED) !== attempt.proven, "Saved is the proof");
  say(
    (text === COPY_WAITING_PICKUP) !== (held(c) && !attempt.proven),
    "waiting for pickup is what the host holds",
  );
  const withdrew =
    withdrawal === "confirmed" ||
    finals.includes("guest_withdrew") ||
    (state?.kind === "closed" && state.cause === "withdrawn");
  say(text === COPY_WITHDRAWN && !withdrew, "Withdrawn unproven");
  say(text === COPY_EXPIRED_KEPT && c.probe !== "present", "kept, unseen");
  say(offersLocalSave && c.probe !== "present", "saves what is not there");
  say(hint === HINT_NO_COPY && !gone(c), "no copy, though there is one");
  say(hint === HINT_ASK_HOST && c.probe !== "unknown", "a copy it can see");

  const own =
    state?.kind === "closed" && ["refused", "withdrawn"].includes(state.cause);
  /* A newer link takes over what the one before would be refused for. */
  const moves = attempt.refused?.reason;
  if (
    c.newer &&
    unfinished(c.record) &&
    attempt.sealing &&
    !finals.length &&
    (moves === "expired" || moves === "over_budget" || moves === "out_of_scope")
  ) {
    say(!mayReplace(attempt, NEWER.key, false), "a newer link moves nothing");
  }
  if (finals.length && !held(c) && !own && withdrawal !== "confirmed") {
    const phases = finals.map((kind) => finalPhase(state, kind));
    say(!phases.includes(phase), "hides an ending that nothing undoes");
  }
  const blamed = BLAMES[hint];
  if (blamed) {
    const reasons = [told.upload, told.fresh, attempt.ended].map((why) =>
      why && why !== "source_changed" ? why.reason : null,
    );
    const said = blamed.some((reason) => reasons.includes(reason));
    const retired =
      hint === HINT_NEW_LINK &&
      state?.kind === "closed" &&
      state.cause === "key_retired";
    const stuck =
      (hint === HINT_STUCK || hint === HINT_STUCK_ASK) &&
      (c.unusable || attempt.ended === "source_changed" || !attempt.sealing);
    say(!said && !retired && !stuck, "blames what nobody said");
    say(c.newer && goes, "blames an old link though a newer one goes on");
    say(c.newer && hint === HINT_NEW_LINK, "asks for a link that is there");
  }
  const parts = c.record.item.parts?.length;
  const sent = state?.kind === "uploading" && (state.parts.length || parts);
  say(
    (phase === "uploading" || phase === "paused") &&
      row.receipt.bytesStaged !== (sent ? 600 : 0),
    "loses count of its bytes",
  );
  const settled =
    attempt.proven || (state?.kind === "closed" && state.cause === "withdrawn");
  say(
    row.withdrawPending !== (withdrawal === "pending" && !settled),
    "withdrawPending",
  );
  return out;
}

function describeCase(c: Case, where: string, row: InboxItem | undefined) {
  const { attempt, item, withdrawal, told, finals } = c.record;
  const name = (value: unknown) =>
    JSON.stringify(value, (_, v) => (v instanceof Uint8Array ? v[0] : v));
  const { record: _, ...conditions } = c;
  return [
    where,
    `last ${name(attempt.last)} ended ${name(attempt.ended)}`,
    `key ${attempt.sealing !== null} proven ${attempt.proven}`,
    `item ${name(item)} withdrawal ${withdrawal}`,
    `told ${name(told)} finals ${finals.join()}`,
    name(conditions),
    `row ${name(row?.receipt)}`,
  ].join("\n  ");
}

/** The database is out of reach: the row read before may only say less. */
function wrongBlocked(c: Case, row: InboxItem): string[] {
  const copy = localCopyOf(c.probe);
  const [after] = blockedItems([row], new Map([["h", copy]]), c.hostReachable);
  if (!after) return c.hostReachable ? [] : ["blocked: no row"];
  const out: string[] = [];
  const { receipt } = after;
  const was = goesOn(row.receipt);
  if (receipt.text === COPY_UPLOADING && !receipt.hint)
    out.push("blocked: moves");
  if (receipt.offersRetry) out.push("blocked: a button that cannot work");
  if (goesOn(receipt) !== was) out.push("blocked: flips");
  if (!was && receipt.text !== row.receipt.text) out.push("blocked: rewords");
  if (receipt.bytesStaged !== row.receipt.bytesStaged) {
    out.push("blocked: loses count of its bytes");
  }
  return out;
}

describe("every row an upload can have", () => {
  let all: Case[] = [];
  beforeAll(() => {
    all = cases(reachable());
  }, 60_000);

  it("is walked in full", () => {
    /*
     * A walk that lost a branch would pass everything else. An ending that
     * bars nothing is not kept beside a state past `uploading`, so there are
     * fewer records than when it was.
     */
    expect(all.length).toBeGreaterThan(36_000);
  });

  it("claims only what the client was told, whatever the connection does", () => {
    const found = new Map<string, { times: number; first: string }>();
    const fail = (what: string, text: () => string) => {
      const known = found.get(what);
      if (known) known.times += 1;
      else found.set(what, { times: 1, first: text() });
    };
    for (const c of all) {
      let first: string | null = null;
      for (const net of NETS) {
        const world = worldOf(c, net);
        const after = { ...world, status: reloaded(world.status) };
        for (const [where, shown] of [
          [net, world],
          [`${net} reloaded`, after],
        ] as const) {
          const row = rowOf(shown);
          for (const what of wrong(c, row, net === "heard")) {
            fail(what, () => describeCase(c, where, row));
          }
          for (const what of row ? wrongBlocked(c, row) : []) {
            fail(what, () => describeCase(c, where, row));
          }
          first ??= claim(row);
          if (claim(row) !== first) {
            fail(
              "flips",
              () => `${describeCase(c, where, row)}\n  was ${first}`,
            );
          }
        }
      }
    }
    expect(
      [...found].map(
        ([what, { times, first }]) => `${what} x${times}\n  ${first}`,
      ),
    ).toEqual([]);
  }, 60_000);
});
