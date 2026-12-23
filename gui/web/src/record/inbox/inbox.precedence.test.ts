/**
 * A refusal the sending page still holds, against a newer status answer, read
 * with the broker heard, silent, offline and after a reload.
 */

import { describe, expect, it } from "vitest";
import { seedKeeper } from "../../test/inbox/keeperRig";
import type { Rig } from "../../test/inbox/rig";
import { item, setupRigs, started } from "../../test/inbox/scenarios";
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
/** Past every backoff, so a held refusal has had its next run. */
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
];

const REASONS = REFUSAL_REASONS.filter(
  (reason) => REASON_CLASS[reason] !== "ended",
);
const HELD = [null, ...REASONS];
const LATEST = ["grant", ...REASONS] as const;
type Held = (typeof HELD)[number];
type Latest = (typeof LATEST)[number];

/** The refusal the row must read, or null when the upload goes on. */
function standing(held: Held, latest: Latest): RefusalReason | null {
  if (latest !== "grant" && ALSO_RESERVED.includes(latest)) return latest;
  if (held === null) return null;
  const kind = REASON_CLASS[held];
  if (kind === "stuck") return held;
  return kind === "paused" && latest !== "grant" ? held : null;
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

describe("a held refusal against a newer answer", () => {
  it.each(HELD)(
    "reads the lasting refusal in force, held %s",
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
