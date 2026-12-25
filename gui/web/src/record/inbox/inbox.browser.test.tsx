import { sha256 } from "@noble/hashes/sha2.js";
import { shake256 } from "@noble/hashes/sha3.js";
import { expect, it } from "vitest";
import { commands } from "vitest/browser";
import vector from "../../../../../tests/fixtures/guest_inbox/suite2_vector.json";
import { openManifest, unwrapContentKey } from "../../test/inbox/hostOpen";
import { PARTICIPANT, SESSION, seedKeeper } from "../../test/inbox/keeperRig";
import { createRig, fragmentOf, LINK } from "../../test/inbox/rig";
import { item, openAndAccept } from "../../test/inbox/scenarios";
import { createAttemptStore, INBOX_DB_NAME } from "./attemptStore";
import type { InboxBroker } from "./broker";
import { openBrowserInbox } from "./browserDeps";
import { digestWav } from "./digest.worker";
import { createDigestClient } from "./digestClient";
import { publishPageHold } from "./pageHold";
import type { InboxDeps } from "./ports";
import { browserChannel, browserLocks } from "./ports";
import { inboxChannelName } from "./presence";
import { COPY_WITHDRAWN } from "./receipt";
import { sealManifest, sealPart } from "./seal";
import {
  encodeManifest,
  fromHex,
  PCM_PART_BYTES,
  parseHeader,
  toHex,
  XWING_PK_LEN,
} from "./wire";

it("opens and reproduces the committed vector", async () => {
  const header = parseHeader(fromHex(vector.header_hex));
  const ck = fromHex(vector.inputs.ck_hex);
  const inboxSk = fromHex(vector.inputs.inbox_sk_hex);
  const opened = await unwrapContentKey(inboxSk, header, "inbox");
  expect(toHex(opened)).toBe(vector.inputs.ck_hex);
  const manifestCt = fromHex(vector.manifest_ciphertext_hex);
  const manifest = await openManifest(ck, header, manifestCt);
  const { seed, length } = vector.inputs.pcm;
  const pcm = shake256(new TextEncoder().encode(seed), { dkLen: length });
  for (const [seq, expected] of vector.part_ciphertext_sha256_hex.entries()) {
    const plain = pcm.subarray(
      seq * PCM_PART_BYTES,
      (seq + 1) * PCM_PART_BYTES,
    );
    const part = await sealPart(ck, header, seq, plain, manifest.partSha256);
    expect(toHex(sha256(part))).toBe(expected);
  }
  const sealed = await sealManifest(ck, header, encodeManifest(manifest));
  expect(toHex(sealed)).toBe(vector.manifest_ciphertext_hex);
});

function emptyDatabase(): Promise<unknown> {
  return new Promise((resolve) => {
    indexedDB.deleteDatabase(INBOX_DB_NAME).onsuccess = resolve;
  });
}

it("lets one of two connections create an attempt", async () => {
  await emptyDatabase();
  const input = (mark: number) => ({
    frozen: {
      v: 1 as const,
      capabilityId: "00".repeat(16),
      linkKey: "s/p/link",
      segmentKey: "s/p/0/0/abc",
      takeIndex: 0,
      segmentIndex: 0,
      kind: "keeper" as const,
      takeRef: new Uint8Array(32),
      envelopeId: new Uint8Array(16),
      wavPath: "a.wav",
      fileSha256: new Uint8Array(32),
      wavByteLength: 100,
      header: new Uint8Array(8).fill(mark),
    },
    sealing: {
      ck: new Uint8Array(32),
      manifest: new Uint8Array(1),
      partSha256: [new Uint8Array(32)],
    },
  });
  const [one, two] = [createAttemptStore(), createAttemptStore()];
  await one.openLink({
    key: "s/p/link",
    capabilityId: "00".repeat(16),
    linkSecret: new Uint8Array(32),
    inboxPk: new Uint8Array(XWING_PK_LEN),
    recoveryPk: new Uint8Array(XWING_PK_LEN),
    sessionId: "s",
    participantId: "p",
    openedAtMs: 0,
  });
  const results = await Promise.all([
    one.freeze(input(1), null, 0),
    two.freeze(input(2), null, 0),
  ]);
  expect(results.filter((result) => result.won)).toHaveLength(1);
  expect(await one.all()).toHaveLength(1);
});

it("holds the tab lease exclusively and hands it over", async () => {
  const locks = browserLocks();
  if (!locks) throw new Error("no Web Locks in this browser");
  const order: string[] = [];
  const { signal } = new AbortController();
  let release = () => {};
  const first = locks.request("inbox-test", { signal }, async () => {
    order.push("first");
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    order.push("released");
  });
  const second = locks.request("inbox-test", { signal }, async () => {
    order.push("second");
  });
  await expect.poll(() => order).toEqual(["first"]);
  release();
  await Promise.all([first, second]);
  expect(order).toEqual(["first", "released", "second"]);
});

it("hashes in a worker as it does on the page", async () => {
  const wav = new Uint8Array(44 + PCM_PART_BYTES + 12).map((_, i) => i % 251);
  const blob = new Blob([wav]);
  const digest = await createDigestClient()(blob);
  expect(digest).toEqual(await digestWav(blob));
});

/**
 * Two tabs over the browser's own IndexedDB, Web Locks and BroadcastChannel.
 * The first PUT never ends by itself, as on a stalled network.
 */
async function stalledUpload() {
  await emptyDatabase();
  const r = createRig();
  await seedKeeper(r.sink);
  const signals: AbortSignal[] = [];
  const broker: InboxBroker = Object.assign(Object.create(r.broker), {
    put: (...args: Parameters<InboxBroker["put"]>) => {
      const [, , signal] = args;
      signals.push(signal as AbortSignal);
      if (signals.length > 1) return r.broker.put(args[0], args[1]);
      return new Promise<"failed">((resolve) => {
        signal?.addEventListener("abort", () => resolve("failed"));
      });
    },
  });
  const tab = () =>
    r.client({
      broker,
      store: createAttemptStore(),
      locks: browserLocks(),
      channel: browserChannel("sharecut-guest-inbox-test"),
    });
  const first = tab();
  await openAndAccept(first);
  await first.start();
  await expect.poll(() => signals.length).toBe(1);
  return { r, tab, first, signals };
}

it("stops one tab's upload when another tab withdraws", async () => {
  const { r, tab, first, signals } = await stalledUpload();
  const second = tab();
  await second.start();
  expect(second.getSnapshot().leader).toBe(false);
  await second.withdraw(0);
  await expect.poll(() => signals[0]?.aborted).toBe(true);
  await expect.poll(() => item(first).receipt.text).toBe(COPY_WITHDRAWN);
  await expect.poll(() => item(second).receipt.text).toBe(COPY_WITHDRAWN);
  expect(signals).toHaveLength(1);
  r.stopAll();
});

it("stops an upload, gives up the lease and finishes after a start", async () => {
  const { r, first, signals } = await stalledUpload();
  first.stop();
  await expect.poll(() => signals[0]?.aborted).toBe(true);
  await first.start();
  await expect.poll(() => item(first).receipt.phase).toBe("waiting_for_host");
  expect(first.getSnapshot().leader).toBe(true);
  r.stopAll();
});

it("holds the upload while another tab can reach the host", async () => {
  await emptyDatabase();
  const r = createRig();
  await seedKeeper(r.sink);
  const tab = (hostReachable: boolean) =>
    r.client({
      store: createAttemptStore(),
      locks: browserLocks(),
      channel: browserChannel("sharecut-guest-inbox-presence"),
      hostReachable: { get: () => hostReachable, subscribe: () => () => {} },
    });
  const sender = tab(false);
  await sender.start();
  const inRoom = tab(true);
  await inRoom.start();
  await openAndAccept(inRoom);
  await expect
    .poll(async () => (await navigator.locks.query()).held?.length)
    .toBeGreaterThanOrEqual(2);
  await inRoom.whenIdle();
  await sender.whenIdle();
  expect(r.broker.envelopes.size).toBe(0);
  inRoom.stop();
  await expect.poll(() => r.broker.envelopes.size).toBe(1);
  r.stopAll();
});

it("does not take this page's own hold for another tab's", async () => {
  await emptyDatabase();
  const r = createRig();
  await seedKeeper(r.sink);
  let reachable = true;
  const changes = new Set<() => void>();
  const signal = {
    get: () => reachable,
    subscribe(changed: () => void) {
      changes.add(changed);
      return () => {
        changes.delete(changed);
      };
    },
  };
  const release = publishPageHold(SESSION, PARTICIPANT, signal, "this-page");
  const client = r.client({
    store: createAttemptStore(),
    locks: browserLocks(),
    channel: browserChannel(inboxChannelName(SESSION, PARTICIPANT)),
    hostReachable: signal,
    tab: "this-page",
    random: (size) => crypto.getRandomValues(new Uint8Array(size)),
  });
  const blamed: boolean[] = [];
  client.subscribe(() => blamed.push(client.getSnapshot().heldElsewhere));
  await openAndAccept(client);
  await client.start();
  await expect
    .poll(async () => (await navigator.locks.query()).held?.length)
    .toBeGreaterThanOrEqual(3);
  await client.tryNow();
  reachable = false;
  for (const changed of changes) changed();
  await expect.poll(() => r.broker.envelopes.size).toBe(1);
  expect(blamed).not.toContain(true);

  /* Another page's hold is still seen. */
  const other = publishPageHold(
    SESSION,
    PARTICIPANT,
    { get: () => true, subscribe: () => () => {} },
    "another-page",
  );
  await expect.poll(() => client.getSnapshot().heldElsewhere).toBe(true);
  other();
  await expect.poll(() => client.getSnapshot().heldElsewhere).toBe(false);
  release();
  r.stopAll();
});

it("releases the saved file once another tab stops capturing", async () => {
  await emptyDatabase();
  const r = createRig();
  const { wavPath } = await seedKeeper(r.sink);
  let capturing = true;
  let stopped = () => {};
  const tab = (overrides: Partial<InboxDeps>) =>
    r.client({
      store: createAttemptStore(),
      locks: browserLocks(),
      channel: browserChannel("sharecut-guest-inbox-release"),
      ...overrides,
    });
  const sender = tab({});
  await openAndAccept(sender);
  await sender.start();
  await expect.poll(() => item(sender).receipt.phase).toBe("waiting_for_host");
  const recording = tab({
    capturing: {
      get: () => capturing,
      subscribe: (run) => {
        stopped = run;
        return () => {};
      },
    },
  });
  await recording.start();
  await expect
    .poll(async () => (await navigator.locks.query()).held?.length)
    .toBeGreaterThanOrEqual(2);
  const [attempt] = await sender.store.all();
  r.broker.land(
    attempt?.headerHash as string,
    attempt?.frozen.fileSha256 as Uint8Array,
  );
  await sender.tryNow();
  await expect.poll(() => item(sender).receipt.phase).toBe("saved");
  expect(await r.sink.read(wavPath)).not.toBeNull();
  capturing = false;
  stopped();
  await expect.poll(() => r.sink.read(wavPath)).toBeNull();
  r.stopAll();
});

declare module "vitest/browser" {
  interface BrowserCommands {
    cutNetwork: (cut: boolean) => Promise<void>;
  }
}

it("hashes and sends after the network is cut, with the worker already fetched", async () => {
  await emptyDatabase();
  const r = createRig();
  await seedKeeper(r.sink);
  const inbox = await openBrowserInbox({
    broker: r.broker,
    sink: async () => r.sink,
    sessionId: SESSION,
    participantId: PARTICIPANT,
    tab: "page-under-test",
    hostReachable: { get: () => false, subscribe: () => () => {} },
    filesChanged: { subscribe: () => () => {} },
    fragment: fragmentOf(LINK),
  });
  if (!inbox) throw new Error("this browser cannot run the inbox");
  try {
    await commands.cutNetwork(true);
    await expect(fetch("/", { cache: "no-store" })).rejects.toThrow();
    await expect.poll(() => inbox.getSnapshot().needsAcceptance).not.toBeNull();
    const linkKey = inbox.getSnapshot().needsAcceptance?.linkKey as string;
    const { textSha256 } = inbox.disclosure("the host");
    await inbox.acceptDisclosure(linkKey, "the host", textSha256);
    await expect
      .poll(() => item(inbox).receipt.phase, { timeout: 10_000 })
      .toBe("waiting_for_host");
  } finally {
    await commands.cutNetwork(false);
    inbox.stop();
  }
});
