import { sha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import type { LinkKeys } from "../../test/inbox/fakeBroker";
import { bytes, fixture } from "../../test/inbox/fixtures";
import { unwrapContentKey } from "../../test/inbox/hostOpen";
import { SESSION, seedKeeper } from "../../test/inbox/keeperRig";
import { DISCLOSURE_SHA, LINK, type Rig } from "../../test/inbox/rig";
import { calls, item, setupRigs } from "../../test/inbox/scenarios";
import { InboxKeysUnavailableError, KEYS_DEADLINE_MS } from "./inbox";
import { COPY_WAITING_PICKUP, HINT_STUCK } from "./receipt";
import {
  concatBytes,
  encodeFragment,
  SUITE_2,
  toHex,
  XWING_PK_LEN,
} from "./wire";

type Vector = {
  public_keys_hex: string;
  inputs: {
    inbox_sk_hex: string;
    recovery_sk_hex: string;
    link_secret_hex: string;
    capability_id_hex: string;
  };
};

const v = fixture<Vector>("suite2_vector.json");
const keys = bytes(v.public_keys_hex);

/** A suite 2 link: the golden capability and secret under X-Wing keys. */
const PQ: LinkKeys = {
  capabilityId: bytes(v.inputs.capability_id_hex),
  linkSecret: bytes(v.inputs.link_secret_hex),
  inboxPk: keys.slice(0, XWING_PK_LEN),
  recoveryPk: keys.slice(XWING_PK_LEN),
  sessionId: SESSION,
};

const pinnedFragment = (link: LinkKeys = PQ) =>
  encodeFragment({
    linkSecret: link.linkSecret,
    capabilityId: link.capabilityId,
    inboxPkSha256: sha256(link.inboxPk),
    recoveryPkSha256: sha256(link.recoveryPk),
  });

const rig = setupRigs();

function pqRig(): Rig {
  const r = rig();
  r.broker.register(PQ);
  return r;
}

describe("a suite 2 link", () => {
  it("fetches its keys, checks them and stages an envelope both keys open", async () => {
    const r = pqRig();
    const { wav } = await seedKeeper(r.sink);
    const inbox = r.client();
    const key = await inbox.openLink(pinnedFragment());
    await inbox.acceptDisclosure(key, "Sam", DISCLOSURE_SHA);
    await inbox.start();
    await r.settle();
    expect(calls(r, "keys")).toBe(1);
    const [link] = await inbox.store.links();
    expect(link?.inboxPk).toEqual(PQ.inboxPk);
    expect(link?.recoveryPk).toEqual(PQ.recoveryPk);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    const [attempt, stored] = [...r.broker.envelopes.entries()][0] ?? [];
    expect(stored?.header.suiteId).toBe(SUITE_2);
    const inboxSk = bytes(v.inputs.inbox_sk_hex);
    expect((await r.broker.decrypt(attempt ?? "", inboxSk)).wav).toEqual(wav);
    const recoverySk = bytes(v.inputs.recovery_sk_hex);
    const header = stored?.header;
    if (!header) throw new Error("no envelope");
    await expect(
      unwrapContentKey(recoverySk, header, "recovery"),
    ).resolves.toHaveLength(32);
  });

  it("reuses checked keys on a reload, without the broker", async () => {
    const r = pqRig();
    const first = r.client();
    const key = await first.openLink(pinnedFragment());
    r.broker.offline = true;
    const again = r.client();
    expect(await again.openLink(pinnedFragment())).toBe(key);
    expect(calls(r, "keys")).toBe(1);
    expect((await again.store.links()).length).toBe(1);
  });

  it("refuses keys a broker swapped and stores nothing", async () => {
    const r = pqRig();
    r.broker.keysOverride = concatBytes(PQ.recoveryPk, PQ.inboxPk);
    const inbox = r.client();
    await expect(inbox.openLink(pinnedFragment())).rejects.toMatchObject({
      code: "inbox_key_pin_mismatch",
    });
    const flipped = keys.slice();
    flipped[7] = (flipped[7] ?? 0) ^ 1;
    r.broker.keysOverride = flipped;
    await expect(inbox.openLink(pinnedFragment())).rejects.toMatchObject({
      code: "inbox_key_pin_mismatch",
    });
    expect(await inbox.store.links()).toEqual([]);
  });

  it("stops at a broker that cannot hand over the keys", async () => {
    const r = pqRig();
    r.broker.offline = true;
    const inbox = r.client();
    await expect(inbox.openLink(pinnedFragment())).rejects.toBeInstanceOf(
      InboxKeysUnavailableError,
    );
    expect(await inbox.store.links()).toEqual([]);
  });

  it("never stages a suite 1 envelope under a suite 2 capability", async () => {
    const r = pqRig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    const downgraded: LinkKeys = {
      ...PQ,
      inboxPk: LINK.inboxPk,
      recoveryPk: LINK.recoveryPk,
    };
    const key = await inbox.openLink(
      encodeFragment({
        linkSecret: downgraded.linkSecret,
        capabilityId: downgraded.capabilityId,
        inboxPk: downgraded.inboxPk,
        recoveryPk: downgraded.recoveryPk,
      }),
    );
    await inbox.acceptDisclosure(key, "Sam", DISCLOSURE_SHA);
    await inbox.start();
    await r.settle();
    expect(calls(r, "intent")).toBeGreaterThan(0);
    expect(r.broker.envelopes.size).toBe(0);
    expect(item(inbox).receipt).toMatchObject({ hint: HINT_STUCK });
    expect(toHex(sha256(LINK.inboxPk))).not.toBe(toHex(sha256(PQ.inboxPk)));
  });
});

describe("a broker that never answers for the keys", () => {
  it("gives up after the deadline and aborts the call", async () => {
    const r = pqRig();
    let signal: AbortSignal | undefined;
    r.broker.keys = (_auth, given) => {
      signal = given;
      return new Promise(() => {});
    };
    const inbox = r.client();
    const opening = inbox.openLink(pinnedFragment());
    const outcome = opening.then(
      () => "opened",
      (error: unknown) => error,
    );
    await r.pause();
    r.clock.advance(KEYS_DEADLINE_MS - 1);
    await r.pause();
    expect((signal as AbortSignal | undefined)?.aborted).toBe(false);
    r.clock.advance(1);
    expect(await outcome).toBeInstanceOf(InboxKeysUnavailableError);
    expect((signal as AbortSignal | undefined)?.aborted).toBe(true);
    expect(await inbox.store.links()).toEqual([]);
  });

  it("treats a call that throws as unavailable", async () => {
    const r = pqRig();
    r.broker.keys = async () => {
      throw new Error("network");
    };
    await expect(r.client().openLink(pinnedFragment())).rejects.toBeInstanceOf(
      InboxKeysUnavailableError,
    );
  });
});
