/**
 * Files side by side. The broker answers for one file at a time, and much of
 * what it says is true of the whole link, so no row may promise what the last
 * answer to the file beside it rules out. The broker's own rules say what that
 * is; nothing here reads the view.
 */

import { describe, expect, it } from "vitest";
import {
  BLAMES,
  claim,
  FINAL_PHASE,
  finalPhase,
  goesOn,
  sendsAgain,
} from "../../test/inbox/claims";
import {
  GUEST,
  LINK,
  NOW,
  recordOf,
  SEGMENT,
  saysUnder,
  TAKE_KINDS,
  type Trouble,
} from "../../test/inbox/reach";
import { linkAfter } from "../../test/inbox/stamps";
import { REASON_CLASS, type Refused, type WireState } from "./policy";
import { COPY_UPLOADING, COPY_WITHDRAWN } from "./receipt";
import type { Attempt } from "./records";
import type { FileFact } from "./source";
import { itemsOf, type ViewWorld } from "./view";

const NEWER = {
  ...LINK,
  key: `${GUEST}/cap2/keys`,
  accepted: { atMs: 2, textSha256: "" },
};
const OTHER = `${GUEST}/9/0/cc`;

/**
 * Each trouble by itself. Left out: a full host or link and a narrowed one,
 * which the broker says of one file's size or take, so the file beside it
 * cannot be told by them.
 */
const TROUBLES: Readonly<Record<string, Partial<Trouble>>> = {
  none: {},
  expired: { expired: true },
  not_paid: { entitlement: "not_paid" },
  over_quota: { entitlement: "over_quota" },
  down: { entitlement: "down" },
  rekeyed: { rekeyed: true },
  ...Object.fromEntries(
    (["link", "key_retired", "removed", ...TAKE_KINDS] as const).map((kind) => [
      kind,
      { revoked: [kind] },
    ]),
  ),
};
const aboutTake = (name: string) =>
  (TAKE_KINDS as readonly string[]).includes(name);
/** It stands until something changes. A temporary one is retried. */
const lasts = (refused: Refused | null) =>
  refused !== null && REASON_CLASS[refused.reason] !== "temporary";

const KEPT: Readonly<Record<string, WireState | null>> = {
  unreserved: null,
  uploading: { kind: "uploading", parts: [], manifestStaged: false },
  expired: { kind: "closed", cause: "expired" } as WireState,
};

type Case = {
  /** "no attempt", "never asked", or the state of KEPT it was answered with. */
  file: string;
  before: string;
  /** The answer to the file beside it, and whether it came later. */
  beside: string;
  later: boolean;
  sameTake: boolean;
  /** Which link the other file went out under, when a newer one is in force. */
  links: "one" | "both old" | "beside is newer";
};

/**
 * A revocation of the link or the take is there for good and is named first, so
 * no later answer under the same link can be without it.
 */
function reachable(c: Case): boolean {
  if (!(c.file in KEPT) || c.links === "beside is newer") return true;
  const [older, newer] = c.later ? [c.before, c.beside] : [c.beside, c.before];
  const seen = c.sameTake || !(aboutTake(older) || aboutTake(newer));
  return !seen || !TROUBLES[older]?.revoked || older === newer;
}

function cases(): Case[] {
  const out: Case[] = [];
  const names = Object.keys(TROUBLES);
  for (const file of ["no attempt", "never asked", ...Object.keys(KEPT)])
    for (const before of names) {
      const answered = file in KEPT;
      if (!answered && before !== "none") continue;
      for (const beside of names)
        for (const later of answered ? [true, false] : [true])
          for (const sameTake of [true, false])
            for (const links of [
              "one",
              "both old",
              "beside is newer",
            ] as const) {
              const c = { file, before, beside, later, sameTake, links };
              if (reachable(c)) out.push(c);
            }
    }
  return out;
}

const SOURCE = {
  kind: "keeper" as const,
  segmentIndex: 0,
  joinOffsetMs: null,
};

function worldOf(c: Case, net: "heard" | "silent"): ViewWorld {
  const attempts: Attempt[] = [];
  const files: FileFact[] = [];
  const add = (attempt: Attempt | null, segmentKey: string, take: number) => {
    const wavPath = `${segmentKey}.wav`;
    files.push({
      source: { ...SOURCE, takeIndex: take, wavPath },
      segmentKey,
      size: 644,
      version: segmentKey,
    });
    if (attempt) {
      const frozen = {
        ...attempt.frozen,
        segmentKey,
        takeIndex: take,
        wavPath,
      };
      attempts.push({ ...attempt, headerHash: segmentKey, frozen });
    }
  };
  const { fresh } = saysUnder(TROUBLES[c.before] ?? {});
  const state = KEPT[c.file] ?? null;
  add(
    c.file === "no attempt"
      ? null
      : recordOf(state, c.file in KEPT ? NOW - 2_000 : null, fresh),
    SEGMENT,
    0,
  );
  const said = saysUnder(TROUBLES[c.beside] ?? {});
  const beside = recordOf(null, NOW - (c.later ? 1_000 : 3_000), said.fresh);
  const linkKey = c.links === "beside is newer" ? NEWER.key : LINK.key;
  const frozen = { ...beside.frozen, linkKey };
  add({ ...beside, frozen }, OTHER, c.sameTake ? 0 : 9);
  const links = c.links === "one" ? [LINK] : [LINK, NEWER];
  const inOrder = c.later ? attempts : [...attempts].reverse();
  const after = links.map((link) =>
    inOrder.reduce(
      (held, { frozen, last }) =>
        frozen.linkKey === link.key && last ? linkAfter(held, last) : held,
      link,
    ),
  );
  return {
    nowMs: NOW,
    online: true,
    offlineSince: null,
    hostReachable: false,
    guest: GUEST,
    links: after,
    linkInForce: after.at(-1) ?? LINK,
    attempts,
    current: new Map(attempts.map((a) => [a.frozen.segmentKey, a.headerHash])),
    lost: new Set(),
    files,
    withdrawals: new Map(),
    restarts: new Set(),
    probes: new Map(attempts.map((a) => [a.headerHash, "present"])),
    status: {
      silentSince: net === "silent" ? NOW - 60_000 : null,
      answeredAtMs: NOW,
      items: {},
      unusable: {},
    },
  };
}

/**
 * What the client knows to be wrong for this file under one link: a revocation
 * for good, and of the rest the newest answer.
 */
function known(c: Case, linkKey: string): Partial<Trouble> {
  const own = linkKey === LINK.key && c.file in KEPT ? c.before : null;
  const under = c.links === "beside is newer" ? NEWER.key : LINK.key;
  const seen =
    under === linkKey && (c.sameTake || !aboutTake(c.beside)) ? c.beside : null;
  const revoked = [own, seen].flatMap(
    (name) => (name && TROUBLES[name]?.revoked) || [],
  );
  const newest = c.later ? (seen ?? own) : (own ?? seen);
  const { revoked: _, ...rest } = TROUBLES[newest ?? "none"] ?? {};
  return { ...rest, revoked: [...new Set(revoked)] };
}

function wrong(c: Case): string[] {
  const out: string[] = [];
  const heard = itemsOf(worldOf(c, "heard"));
  const row = heard.find((r) => r.segmentKey === SEGMENT);
  if (!row) return ["no row"];
  const old = saysUnder(known(c, LINK.key));
  const now = saysUnder(known(c, c.links === "one" ? LINK.key : NEWER.key));
  const own = saysUnder(c.file in KEPT ? (TROUBLES[c.before] ?? {}) : {});
  const isFinal = (refused: Refused | null) =>
    refused?.revocation
      ? finalPhase(KEPT[c.file], refused.revocation)
      : undefined;
  /*
   * What the next call for it would be told. An upload that is open under the
   * old link asks that one first. A newer link takes it over once it has been
   * refused, though not when the refusal is about the host's plan. Anything else goes to the link in force.
   */
  const live = c.file === "uploading";
  const taken =
    c.links !== "one" &&
    lasts(own.upload) &&
    own.upload?.reason !== "no_entitlement";
  const asksOld = live ? !taken : c.file === "never asked";
  const first = asksOld ? old[live ? "upload" : "fresh"] : null;
  const stays =
    c.links === "one" ||
    !lasts(first) ||
    isFinal(first) ||
    (live && first?.reason === "no_entitlement");
  let why = asksOld && stays ? first : now.fresh;
  if (isFinal(own.fresh)) why = own.fresh;
  const { receipt } = row;
  const final = isFinal(why);
  if (final) return receipt.phase === final ? [] : ["hides a final ending"];
  const goes = !lasts(why) && c.file !== "expired";
  /* A newer link takes it over by itself, so there is nothing to press. */
  const again = c.file === "expired" && c.links === "one" && !now.fresh;
  if (goesOn(receipt) !== goes) out.push(goes ? "stops" : "says it goes on");
  if (sendsAgain(receipt) !== again) {
    out.push(again ? "withholds a Send again" : "Send again that cannot work");
  }
  const blamed = BLAMES[receipt.hint];
  if (blamed && !(why && blamed.includes(why.reason))) {
    out.push("blames what is not so");
  }
  const silent = itemsOf(worldOf(c, "silent"));
  const after = silent.find((r) => r.segmentKey === SEGMENT);
  if (claim(after) !== claim(row)) out.push(`flips to ${claim(after)}`);
  return out.map((what) => `${what}: ${claim(row)}`);
}

describe("a file beside one that was answered", () => {
  it("is held to the newest answer about their link", () => {
    const all = cases();
    expect(all.length).toBeGreaterThan(4_000);
    const found = all.flatMap((c) => {
      const what = wrong(c);
      return what.length ? [`${JSON.stringify(c)} ${what.join("; ")}`] : [];
    });
    expect([found.length, ...found.slice(0, 40)]).toEqual([0]);
  });
});

/* A file with no upload yet: what this device and the link say of it. */

type Unsent = {
  said: string;
  net: "heard" | "silent" | "offline";
  hostReachable: boolean;
  unreadable: boolean;
  /** Whether it was hashed, and which recording was found unusable there. */
  hashed: boolean;
  unusable: "no" | "this" | "another";
  withdrawn: boolean;
  /** A record of this take cannot be read. */
  lost: boolean;
};

function unsent(): Unsent[] {
  const out: Unsent[] = [];
  const both = [false, true];
  for (const said of Object.keys(TROUBLES).filter((name) => !aboutTake(name)))
    for (const net of ["heard", "silent", "offline"] as const)
      for (const hostReachable of both)
        for (const unreadable of both)
          for (const hashed of both)
            for (const unusable of ["no", "this", "another"] as const)
              for (const withdrawn of both)
                for (const lost of both) {
                  const file = {
                    unreadable,
                    hashed,
                    unusable,
                    withdrawn,
                    lost,
                  };
                  out.push({ said, net, hostReachable, ...file });
                }
  return out;
}

function wrongUnsent(c: Unsent): string[] {
  const takeKey = `${GUEST}/0`;
  const wavPath = "keeper.wav";
  const said = saysUnder(TROUBLES[c.said] ?? {}).fresh;
  const answered = {
    attempt: "h",
    state: null,
    next: said ?? ({ kind: "grant" } as const),
  };
  const link = linkAfter(LINK, answered);
  const withdrawal = { key: takeKey, atMs: 1, confirmed: [] };
  const [row] = itemsOf({
    nowMs: NOW,
    online: c.net !== "offline",
    offlineSince: c.net === "offline" ? NOW - 60_000 : null,
    hostReachable: c.hostReachable,
    guest: GUEST,
    links: [link],
    linkInForce: link,
    attempts: [],
    current: new Map(),
    lost: new Set(c.lost ? [takeKey] : []),
    files: [
      {
        source: {
          ...SOURCE,
          takeIndex: 0,
          wavPath,
          ...(c.unreadable ? { unreadable: true } : {}),
        },
        segmentKey: c.hashed ? SEGMENT : null,
        size: 644,
        version: "v",
      },
    ],
    withdrawals: new Map(c.withdrawn ? [[takeKey, withdrawal]] : []),
    restarts: new Set(),
    probes: new Map(),
    status: {
      silentSince: c.net === "silent" ? NOW - 60_000 : null,
      answeredAtMs: NOW - 120_000,
      items: {},
      unusable:
        c.unusable === "no"
          ? {}
          : {
              [wavPath]: {
                segmentKey: c.unusable === "this" ? SEGMENT : OTHER,
                takeIndex: 0,
                segmentIndex: 0,
                kind: "keeper",
                wavByteLength: 644,
              },
            },
    },
  });
  const out: string[] = [];
  if (!row) return c.hostReachable && !c.withdrawn ? [] : ["no row"];
  const { receipt, withdrawPending } = row;
  const { text, phase } = receipt;
  /* An unread record may still have sent something of the take. */
  if (withdrawPending !== (c.withdrawn && c.lost)) out.push("withdrawPending");
  const withdrawn =
    (c.withdrawn && !c.lost) || said?.revocation === "guest_withdrew";
  if ((text === COPY_WITHDRAWN) !== withdrawn) out.push("Withdrawn unproven");
  if (receipt.offersRetry) out.push("Send again with nothing sent");
  if (c.withdrawn) return goesOn(receipt) ? [...out, "goes on"] : out;
  /* Not hashed yet, it is taken for the one last found there. */
  const stuck = c.unusable === "this" || (!c.hashed && c.unusable !== "no");
  const goes = !stuck && !lasts(said) && !c.hostReachable;
  if (goesOn(receipt) !== goes) out.push(goes ? "stops" : "says it goes on");
  const final = said?.revocation && FINAL_PHASE[said.revocation];
  if (final && phase !== final) out.push("hides a final ending");
  if (c.unreadable && text === COPY_UPLOADING && c.net === "heard") {
    if (receipt.hint === "") out.push("sends what it cannot read");
  }
  return out;
}

describe("a file with no upload yet", () => {
  it("promises only what its link and this device allow", () => {
    const found = unsent().flatMap((c) => {
      const what = wrongUnsent(c);
      return what.length ? [`${JSON.stringify(c)} ${what.join("; ")}`] : [];
    });
    expect([found.length, ...found.slice(0, 40)]).toEqual([0]);
  });
});
