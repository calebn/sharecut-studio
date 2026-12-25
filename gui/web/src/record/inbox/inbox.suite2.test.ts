import { describe, expect, it } from "vitest";
import { bytes, vector } from "../../test/inbox/fixtures";
import { unwrapContentKey } from "../../test/inbox/hostOpen";
import { seedKeeper } from "../../test/inbox/keeperRig";
import {
  DISCLOSURE_SHA,
  fragmentOf,
  LINK,
  type Rig,
} from "../../test/inbox/rig";
import { calls, item, setupRigs } from "../../test/inbox/scenarios";
import { InboxKeysUnavailableError, KEYS_DEADLINE_MS } from "./inbox";
import { COPY_WAITING_PICKUP } from "./receipt";
import { concatBytes, SUITE_2 } from "./wire";

const v = vector();
const keys = bytes(v.public_keys_hex);

/** The golden link: suite 2, the only suite, with its X-Wing keys pinned. */
const PQ = LINK;

const pinnedFragment = () => fragmentOf(PQ);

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
    r.broker.keysWhileOffline = false;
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
    r.broker.keysWhileOffline = false;
    const inbox = r.client();
    await expect(inbox.openLink(pinnedFragment())).rejects.toBeInstanceOf(
      InboxKeysUnavailableError,
    );
    expect(await inbox.store.links()).toEqual([]);
  });

  it("refuses a version 1 (suite 1) link and stores nothing", async () => {
    const r = pqRig();
    const inbox = r.client();
    const version1 = `AQ${pinnedFragment().slice(2)}`;
    await expect(inbox.openLink(version1)).rejects.toMatchObject({
      code: "inbox_bad_fragment",
    });
    expect(calls(r, "keys")).toBe(0);
    expect(await inbox.store.links()).toEqual([]);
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
