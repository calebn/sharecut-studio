/** Any one port call fails, before or after its effect, and the end is the same. */

import { describe, expect, it } from "vitest";
import { createFaults, type Faults, withFaults } from "../../test/inbox/faults";
import { seedKeeper, seedRoomTone } from "../../test/inbox/keeperRig";
import { INBOX_SK, LINK, type Rig } from "../../test/inbox/rig";
import { openAndAccept, setupRigs } from "../../test/inbox/scenarios";
import { createAttemptStore, StoreBlockedError } from "./attemptStore";
import { digestWav } from "./digest.worker";
import { takeRefFor } from "./keys";
import type { InboxDeps } from "./ports";
import { PCM_PART_BYTES, ROOM_TONE_TAKE_INDEX, toHex } from "./wire";

const rig = setupRigs();
const MINUTE = 60_000;
/** Later calls of one method repeat the same paths. */
const DEPTH = 4;

const BROKER = [
  "intent",
  "presign",
  "put",
  "complete",
  "status",
  "withdraw",
] as const;
const SINK = ["read", "readBlob"] as const;
const STORE = [
  "links",
  "currents",
  "freeze",
  "get",
  "all",
  "commit",
  "stamp",
  "withdraw",
  "withdrawals",
  "confirmWithdrawal",
  "requests",
  "requestTryNow",
  "prune",
  "status",
  "putStatus",
] as const;

function faulted(r: Rig, faults: Faults): Partial<InboxDeps> {
  const unreachable = { kind: "unreachable", retryAfterMs: null };
  const locked = () => {
    throw new DOMException("locked", "NoModificationAllowedError");
  };
  const blocked = () => {
    throw new StoreBlockedError();
  };
  return {
    broker: withFaults(r.broker, faults, BROKER, (name) => {
      if (name === "put") return "failed";
      return name === "status" ? [unreachable] : unreachable;
    }),
    sink: withFaults(r.sink, faults, SINK, locked),
    store: withFaults(createAttemptStore(r.factory), faults, STORE, blocked),
    digest: withFaults({ digest: digestWav }, faults, ["digest"], () => {
      throw new Error("the hashing worker failed");
    }).digest,
  };
}

async function sweep(faults: Faults): Promise<boolean> {
  const r = rig();
  const two = await seedKeeper(r.sink, {
    takeIndex: 0,
    pcmLength: PCM_PART_BYTES + 1000,
  });
  await seedKeeper(r.sink, { takeIndex: 1, seed: 9 });
  const tone = await seedRoomTone(r.sink);
  const setup = r.client();
  await openAndAccept(setup);
  const overrides = faulted(r, faults);
  const first = r.client(overrides);
  await first.start();
  await r.run(2 * MINUTE);
  /* The guest presses it again when the app says it failed. */
  await first.withdraw(1).catch(() => first.withdraw(1));
  await first.tryNow().catch(() => undefined);
  await r.run(2 * MINUTE);
  first.stop();
  const second = r.client(overrides);
  await second.start();
  await r.run(30 * MINUTE);
  second.stop();
  const label = `${faults.name} ${faults.when} call ${faults.at}`;
  const sent = new Map<number, string[]>();
  for (const [attempt, stored] of r.broker.envelopes) {
    const take = [0, 1, ROOM_TONE_TAKE_INDEX].find(
      (index) => toHex(stored.header.takeRef) === takeRefOf(index),
    ) as number;
    sent.set(take, [...(sent.get(take) ?? []), attempt]);
  }
  for (const [take, expected] of [
    [0, two.wav],
    [ROOM_TONE_TAKE_INDEX, tone.wav],
  ] as const) {
    const attempts = sent.get(take) ?? [];
    expect(attempts, label).toHaveLength(1);
    const [attempt] = attempts as [string];
    expect(r.broker.view(attempt), label).toEqual({ kind: "staged" });
    const opened = await r.broker.decrypt(attempt, INBOX_SK);
    expect(opened.wav, label).toEqual(expected);
  }
  for (const attempt of sent.get(1) ?? []) {
    expect(r.broker.view(attempt), label).toMatchObject({
      kind: "closed",
      cause: "withdrawn",
    });
  }
  expect(r.broker.reservations(LINK.capabilityId), label).toBe(
    r.broker.envelopes.size,
  );
  r.stopAll();
  return faults.fired;
}

function takeRefOf(take: number): string {
  return toHex(takeRefFor(LINK.linkSecret, LINK.sessionId, take));
}

describe("faults", () => {
  it.each([...new Set([...BROKER, ...SINK, ...STORE, "digest"])])(
    "survives a fault around %s",
    async (method) => {
      for (const when of ["before", "after"] as const) {
        for (let at = 1; at <= DEPTH; at += 1) {
          if (!(await sweep(createFaults(method, at, when)))) break;
        }
      }
    },
    120_000,
  );
});
