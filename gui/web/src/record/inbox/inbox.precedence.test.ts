/**
 * An upload that was refused, against a newer status answer, read with the
 * broker heard, silent, offline and after a reload.
 */

import { describe, expect, it } from "vitest";
import { reservationFor } from "../../test/inbox/brokerRules";
import { seedKeeper } from "../../test/inbox/keeperRig";
import { LINK, type Rig } from "../../test/inbox/rig";
import { item, setupRigs, started, view } from "../../test/inbox/scenarios";
import type { Reply } from "./broker";
import {
  REASON_CLASS,
  REFUSAL_REASONS,
  type RefusalReason,
  type Refused,
} from "./policy";
import {
  type GuestReceipt,
  HINT_ASK_KEEP,
  HINT_HOST_CANNOT_TAKE,
  HINT_LINK_FULL,
  HINT_NOT_COVERED,
  HINT_RENEW_LINK,
  HINT_STUCK,
  HINT_UNREACHABLE,
} from "./receipt";

const rig = setupRigs();
/** Past the longest silence a row keeps to itself. */
const SILENT = 11_000;
/** Past every backoff, so a refused upload has had its next run. */
const LATER = 60 * 60_000;

const WORDS: Partial<Record<RefusalReason, string>> = {
  expired: HINT_RENEW_LINK,
  no_entitlement: HINT_ASK_KEEP,
  over_quota: HINT_HOST_CANNOT_TAKE,
  capacity: HINT_HOST_CANNOT_TAKE,
  over_budget: HINT_LINK_FULL,
  out_of_scope: HINT_NOT_COVERED,
  part_invalid: HINT_STUCK,
  unknown_suite: HINT_STUCK,
};
/** A fresh header refused for these also means it for one already reserved. */
const ALSO_RESERVED: readonly RefusalReason[] = [
  "expired",
  "no_entitlement",
  "out_of_scope",
  "unknown_suite",
];

const REASONS = REFUSAL_REASONS.filter(
  (reason) => REASON_CLASS[reason] !== "ended",
);
const HELD = [null, ...REASONS];
/** Only a presign is refused for these: no status names one or takes it back. */
const OF_A_PRESIGN: readonly RefusalReason[] = [
  "part_invalid",
  "presign_unavailable",
];
const LATEST = [
  "grant",
  ...REASONS.filter((reason) => !OF_A_PRESIGN.includes(reason)),
] as const;
type Held = (typeof HELD)[number];
type Latest = (typeof LATEST)[number];

/**
 * The refusal the row must read, or null when the upload goes on. The broker
 * keeps the room of what is reserved, so an answer that there is no room for
 * more ends an earlier pause, unless that was for the same.
 */
function standing(held: Held, latest: Latest): RefusalReason | null {
  if (latest !== "grant" && ALSO_RESERVED.includes(latest)) return latest;
  if (held === null || REASON_CLASS[held] === "temporary") return null;
  if (OF_A_PRESIGN.includes(held)) return held;
  if (latest === "entitlement_unavailable") {
    return REASON_CLASS[held] === "stuck" ? held : null;
  }
  return latest === held ? held : null;
}

const refusal = (reason: RefusalReason): Refused => ({
  kind: "refused",
  reason,
  revocation: null,
});

const silence = async () => ({
  kind: "unreachable" as const,
  retryAfterMs: null,
});

function naming<T>(reply: Reply<T>, latest: Latest): Reply<T> {
  if (reply.kind === "unreachable") return reply;
  const next =
    latest === "grant" ? { kind: "grant" as const } : refusal(latest);
  return { ...reply, snapshot: { ...reply.snapshot, next } };
}

/** The receipts of one upload that met `held` and then heard `latest`. */
async function readings(r: Rig, held: Held, latest: Latest) {
  await seedKeeper(r.sink);
  const presign = r.broker.presign.bind(r.broker);
  r.broker.presignRefusal = held;
  /* The refusing reply names what it refused, as a broker would. */
  r.broker.presign = held
    ? async (...args) => naming(await presign(...args), held)
    : silence;
  const first = await started(r);

  const status = r.broker.status.bind(r.broker);
  r.broker.status = async (...args) =>
    (await status(...args)).map((reply) => naming(reply, latest));
  r.broker.presign = silence;
  r.broker.intent = silence;
  /* A stuck upload has no timer. */
  await first.tryNow();
  await r.run(LATER);
  await first.tryNow();
  await r.run(0);

  const seen: { where: string; receipt: GuestReceipt; out: boolean }[] = [];
  const read = (inbox: typeof first, where: string, out: boolean) =>
    seen.push({ where, receipt: item(inbox).receipt, out });
  read(first, "heard", false);
  await r.run(SILENT);
  read(first, "silent", false);

  first.stop();
  const second = r.client();
  await second.start();
  await r.settle();
  read(second, "heard reloaded", false);

  r.broker.offline = true;
  r.set({ online: false });
  await r.run(SILENT);
  read(second, "offline", true);

  second.stop();
  const third = r.client();
  await third.start();
  await r.run(SILENT);
  read(third, "offline reloaded", true);
  third.stop();
  return seen;
}

describe("a refused upload against a newer answer", () => {
  it.each(HELD)(
    "reads the lasting refusal in force, refused %s",
    async (held) => {
      const wrong: string[] = [];
      for (const latest of LATEST) {
        const reason = standing(held, latest);
        for (const { where, receipt, out } of await readings(
          rig(),
          held,
          latest,
        )) {
          const { phase, hint } = receipt;
          let right: boolean;
          if (reason) right = phase === "paused" && hint === WORDS[reason];
          else if (out) right = hint === HINT_UNREACHABLE;
          /* Online, a short silence may or may not have been said yet. */ else
            right = phase === "uploading" || hint === HINT_UNREACHABLE;
          if (!right) wrong.push(`${latest} ${where}: ${phase} ${hint}`);
        }
      }
      expect(wrong).toEqual([]);
    },
    30_000,
  );
});

/* The same with the broker's own rules, and no answer rewritten. */
describe("a pause the host has lifted while the link has no room to spare", () => {
  const paused = {
    expired: HINT_RENEW_LINK,
    no_entitlement: HINT_ASK_KEEP,
  } as const;

  it.each([
    ["expired", "over_budget"],
    ["expired", "capacity"],
    ["no_entitlement", "over_budget"],
    ["no_entitlement", "capacity"],
  ] as const)("is over: %s, then %s for a new upload", async (held, room) => {
    const r = rig();
    await seedKeeper(r.sink);
    const { entitlement } = r.broker;
    const presign = r.broker.presign.bind(r.broker);
    r.broker.presign = silence;
    const inbox = await started(r);
    if (held === "expired") r.broker.expire(LINK.capabilityId);
    else r.broker.entitlement = { reason: "not_paid", capacity_bytes: 0 };
    r.broker.presign = presign;
    await r.run(LATER);
    expect(item(inbox).receipt.hint).toBe(paused[held]);

    r.broker.renew(LINK.capabilityId);
    r.broker.entitlement = entitlement;
    if (room === "capacity") {
      r.broker.entitlement = { reason: "ok", capacity_bytes: 0 };
    } else {
      const [sent] = [...r.broker.envelopes.values()];
      if (sent?.envelope.kind !== "uploading") throw new Error("not reserved");
      const { header } = sent.envelope;
      r.broker.setMaxBytes(LINK.capabilityId, reservationFor(header));
    }
    const { intent } = r.broker;
    r.broker.intent = silence;
    r.broker.presign = silence;
    await inbox.tryNow();
    await r.run(0);
    expect(item(inbox).receipt).toMatchObject({ phase: "uploading", hint: "" });
    await r.run(SILENT);
    expect(["", HINT_UNREACHABLE]).toContain(item(inbox).receipt.hint);

    inbox.stop();
    r.broker.offline = true;
    r.set({ online: false });
    const next = r.client();
    await next.start();
    await r.run(SILENT);
    expect(item(next).receipt.hint).toBe(HINT_UNREACHABLE);

    r.broker.intent = intent;
    r.broker.presign = presign;
    r.broker.offline = false;
    r.set({ online: true });
    await r.run(LATER);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});
