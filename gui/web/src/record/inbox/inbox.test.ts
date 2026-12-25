import { sha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  seedRoomTone,
} from "../../test/inbox/keeperRig";
import {
  DISCLOSURE_SHA,
  fragmentOf,
  INBOX_SK,
  LINK,
  type Rig,
} from "../../test/inbox/rig";
import {
  calls,
  envelope,
  heldPuts,
  hexBytes,
  item,
  L2,
  openAndAccept,
  sendAgain,
  setupRigs,
  started,
  tabs,
  view,
} from "../../test/inbox/scenarios";
import {
  COPY_PAUSED,
  COPY_SAVED,
  COPY_UPLOADING,
  COPY_WAITING_PICKUP,
  COPY_WITHDRAWN,
  HINT_STUCK,
  HINT_UNREACHABLE,
} from "./receipt";
import { PCM_PART_BYTES, toHex } from "./wire";

const rig = setupRigs();

const TWO_PARTS = PCM_PART_BYTES + 1000;

describe("sending", () => {
  it("stages a segment and room tone the host can read back", async () => {
    const r = rig();
    const { wav } = await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const tone = await seedRoomTone(r.sink);
    const inbox = await started(r);
    expect(inbox.getSnapshot().items.map((i) => i.receipt.text)).toEqual([
      COPY_WAITING_PICKUP,
      COPY_WAITING_PICKUP,
    ]);
    const [first, second] = [...r.broker.envelopes.keys()];
    expect((await r.broker.decrypt(first as string, INBOX_SK)).wav).toEqual(
      wav,
    );
    expect((await r.broker.decrypt(second as string, INBOX_SK)).wav).toEqual(
      tone.wav,
    );
    for (const stored of await inbox.store.all()) {
      expect(stored.sealing).toBeNull();
    }
  });

  it("sends nothing until the disclosure is accepted", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    await inbox.openLink(fragmentOf(LINK));
    await inbox.start();
    await r.settle();
    expect(calls(r, "keys")).toBe(1);
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
    const asked = inbox.getSnapshot().needsAcceptance;
    expect(asked?.capabilityId).toBe(toHex(LINK.capabilityId));
    await inbox.acceptDisclosure(asked?.linkKey ?? "", "Sam", DISCLOSURE_SHA);
    await r.settle();
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("refuses a hash that is not of the text shown", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    const id = await inbox.openLink(fragmentOf(LINK));
    await inbox.start();
    for (const [host, hash] of [
      ["Sam", "00".repeat(32)],
      ["Alex", DISCLOSURE_SHA],
    ] as const) {
      await expect(inbox.acceptDisclosure(id, host, hash)).rejects.toThrow(
        /disclosure/,
      );
    }
    await r.settle();
    expect(inbox.getSnapshot().needsAcceptance?.linkKey).toBe(id);
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
    const shown = inbox.disclosure("Alex");
    await inbox.acceptDisclosure(id, "Alex", shown.textSha256);
    await r.settle();
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("sends nothing with a swapped key set before it is accepted", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const attacker = {
      ...LINK,
      inboxPk: LINK.recoveryPk,
      recoveryPk: LINK.inboxPk,
    };
    const before = r.broker.envelopes.size;
    r.broker.offerKeys(attacker);
    await inbox.openLink(fragmentOf(attacker));
    await seedKeeper(r.sink, { takeIndex: 1, seed: 7 });
    r.filesChanged();
    await r.run(60_000);
    expect(inbox.getSnapshot().needsAcceptance).toMatchObject({
      keysChanged: true,
    });
    const sent = [...r.broker.envelopes.values()].slice(before);
    for (const stored of sent) {
      expect(toHex(stored.header.inboxKeyId)).toBe(
        toHex(sha256(LINK.inboxPk).slice(0, 8)),
      );
    }
    expect(sent).toHaveLength(1);
  });

  it("sends one part at a time while capturing, three otherwise", async () => {
    for (const [capturing, most] of [
      [true, 1],
      [false, 3],
    ] as const) {
      const r = rig();
      r.set({ capturing: capturing });
      await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
      const released = heldPuts(r);
      const inbox = r.client();
      await openAndAccept(inbox);
      void inbox.start();
      expect(Math.max(...(await released()))).toBe(most);
      expect(view(r)).toEqual({ kind: "staged" });
    }
  });

  it("does not put a landed part again after an interruption", async () => {
    const r = rig();
    r.set({ capturing: true });
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      const result = await put(url, body);
      if (url.url.includes("p00000.bin")) r.broker.offline = true;
      return result;
    };
    const inbox = await started(r);
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    r.broker.offline = false;
    r.broker.put = put;
    await r.run(60_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    const firstPartPuts = r.broker.log.filter(
      (entry) =>
        entry.method === "put" &&
        String(entry.values[0]).includes("p00000.bin"),
    );
    expect(firstPartPuts).toHaveLength(1);
  });

  it("starts no parts while the host can be reached", async () => {
    const r = rig();
    r.set({ hostReachable: true });
    await seedKeeper(r.sink);
    const inbox = await started(r);
    expect(calls(r, "intent")).toBe(0);
    expect(calls(r, "put")).toBe(0);
    r.set({ hostReachable: false });
    await r.settle();
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("releases the WAV only after a proof it can verify", async () => {
    const r = rig();
    const { wavPath, fileSha256 } = await seedKeeper(r.sink);
    const inbox = await started(r);
    expect(await r.sink.read(wavPath)).not.toBeNull();
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(30_000);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    expect(await r.sink.read(wavPath)).toBeNull();
  });
});

describe("a file that cannot be sent", () => {
  it("is listed as waiting for the host, and nothing is sent", async () => {
    const r = rig();
    const { wavPath, wav } = await seedKeeper(r.sink);
    const changed = wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await r.sink.write(wavPath, changed);
    const inbox = await started(r);
    expect(item(inbox).receipt).toMatchObject({
      phase: "free_path",
      hint: HINT_STUCK,
      offersLocalSave: true,
      offersRetry: false,
    });
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
  });
});

describe("an unreachable broker", () => {
  it("changes nothing for nine seconds, then reads paused, then recovers", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    r.broker.offline = true;
    const inbox = await started(r);
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    await r.run(9000);
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    await r.run(2000);
    expect(item(inbox).receipt).toMatchObject({
      text: COPY_PAUSED,
      hint: HINT_UNREACHABLE,
      offersRetry: false,
    });
    r.broker.offline = false;
    await r.run(60_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("reads paused at once when the browser is offline", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    r.set({ online: false });
    const inbox = await started(r);
    expect(item(inbox).receipt.text).toBe(COPY_PAUSED);
  });

  it("keeps a staged receipt and verifies Saved again", async () => {
    const r = rig();
    const { fileSha256 } = await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.offline = true;
    await r.run(30_000);
    await r.run(20_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    r.broker.offline = false;
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(300_000);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    inbox.stop();
    r.broker.offline = true;
    const again = r.client();
    await again.start();
    await r.settle();
    expect(item(again).receipt.text).toBe(COPY_SAVED);
  });
});

describe("refusals", () => {
  it("resumes a paused upload by itself once the link is renewed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.entitlement = { reason: "not_paid", capacity_bytes: 0 };
    const inbox = await started(r);
    expect(calls(r, "intent")).toBe(1);
    await r.run(59_000);
    expect(calls(r, "intent")).toBe(1);
    r.broker.entitlement = { reason: "ok", capacity_bytes: 10 ** 12 };
    await r.run(1000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("starts a pause at one minute, however long the outage before it", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.entitlement = { reason: "not_paid", capacity_bytes: 0 };
    r.broker.offline = true;
    await started(r);
    await r.run(20 * 60_000);
    r.broker.offline = false;
    const before = calls(r, "intent");
    /* Until the first intent is refused, which an outage delays by a minute. */
    for (let s = 0; s < 120 && calls(r, "intent") === before; s += 1) {
      await r.run(1000);
    }
    expect(calls(r, "intent")).toBe(before + 1);
    for (const wait of [60_000, 120_000, 240_000]) {
      const sent = calls(r, "intent");
      await r.run(wait - 2000);
      expect(calls(r, "intent")).toBe(sent);
      await r.run(2000);
      expect(calls(r, "intent")).toBe(sent + 1);
    }
  });

  it("does not complete a take withdrawn while its manifest was on the way", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      const result = await put(url, body);
      /* Written only, as by a tab this one has not heard from yet. */
      if (calls(r, "put") === 2) {
        await inbox.store.withdraw(
          `${SESSION}/${PARTICIPANT}`,
          0,
          r.clock.now(),
        );
      }
      return result;
    };
    await openAndAccept(inbox);
    await inbox.start();
    await r.settle();
    expect(calls(r, "put")).toBe(2);
    expect(calls(r, "complete")).toBe(0);
  });

  it("sends a stuck upload again only when asked", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "part_invalid";
    const inbox = await started(r);
    expect(item(inbox).receipt).toMatchObject({
      phase: "paused",
      hint: HINT_STUCK,
    });
    const before = r.broker.log.length;
    await r.run(24 * 3_600_000);
    r.wake();
    await r.settle();
    expect(r.broker.log).toHaveLength(before);
    r.broker.presignRefusal = null;
    await inbox.tryNow();
    await r.settle();
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("backs off instead of looping when a put says it already exists", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "exists";
    const inbox = await started(r);
    expect(calls(r, "complete")).toBe(1);
    expect(calls(r, "put")).toBe(2);
    r.broker.putAnswer = null;
    await r.run(1000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("presigns again at once when a url expired, then backs off", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "expired";
    await started(r);
    expect(calls(r, "presign")).toBe(2);
    expect(calls(r, "put")).toBe(2);
  });

  it("waits for Send again after a close", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.host(envelope(r), { type: "host_refused", kind: "bad_digest" });
    await r.run(30_000);
    expect(item(inbox).receipt.offersRetry).toBe(true);
    const before = r.broker.envelopes.size;
    await r.run(3_600_000);
    expect(r.broker.envelopes.size).toBe(before);
    await sendAgain(inbox, item(inbox));
    await r.settle();
    expect(r.broker.envelopes.size).toBe(before + 1);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("starts again under a newly accepted link, but not for live files", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    await seedKeeper(r.sink, { takeIndex: 1, seed: 7 });
    const inbox = await started(r);
    const [first] = [...r.broker.envelopes.keys()];
    r.broker.host(first as string, {
      type: "key_retired",
      key_id: toHex(sha256(LINK.inboxPk).slice(0, 8)),
    });
    await r.run(30_000);
    r.broker.register(L2);
    await openAndAccept(inbox, L2);
    await r.run(60_000);
    expect(r.broker.envelopes.size).toBe(3);
  });
});

describe("withdrawing", () => {
  it("shows Withdrawn only once the broker says so", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.offline = true;
    await inbox.withdraw(0);
    await r.settle();
    expect(item(inbox)).toMatchObject({ withdrawPending: true });
    expect(item(inbox).receipt.text).not.toBe(COPY_WITHDRAWN);
    r.broker.offline = false;
    await r.run(60_000);
    expect(item(inbox)).toMatchObject({ withdrawPending: false });
    expect(item(inbox).receipt.text).toBe(COPY_WITHDRAWN);
    await seedKeeper(r.sink, { takeIndex: 0, segmentIndex: 1, seed: 3 });
    await r.settle();
    expect(r.broker.envelopes.size).toBe(1);
  });
});

describe("tabs", () => {
  it("lets one client send and hands over when it closes", async () => {
    const r = rig();
    const locks = new FakeLocks();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const one = await started(r, { locks });
    const two = r.client({ locks });
    await two.start();
    await r.settle();
    const sends = r.broker.log.length;
    await r.run(0);
    expect(r.broker.log).toHaveLength(sends);
    r.broker.offline = false;
    one.stop();
    await r.run(60_000);
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("stays safe with no lock manager: identical bytes, one record", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const one = r.client();
    await openAndAccept(one);
    const two = r.client();
    await Promise.all([one.start(), two.start()]);
    await r.settle();
    await r.run(60_000);
    await r.settle();
    expect(r.broker.envelopes.size).toBe(1);
    expect(await one.store.all()).toHaveLength(1);
    expect(r.broker.view(envelope(r))).toEqual({ kind: "staged" });
  });
});

describe("a waiting tab", () => {
  const pair = async (r: Rig) => {
    const locks = new FakeLocks();
    const one = await started(r, tabs(r, locks));
    const two = r.client(tabs(r, locks));
    await two.start();
    await r.settle();
    return { one, two };
  };

  it("shows the refusal the sending tab is waiting out", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "no_entitlement";
    const { one, two } = await pair(r);
    expect(item(one).receipt.phase).toBe("paused");
    expect(item(two).receipt).toEqual(item(one).receipt);
    r.broker.presignRefusal = null;
    await r.run(60_000);
    await r.settle();
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("says unreachable when the sending tab does, and recovers", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const { one, two } = await pair(r);
    expect(item(two).receipt.text).toBe(COPY_UPLOADING);
    await r.run(11_000);
    await r.settle();
    expect(item(two).receipt).toMatchObject({
      text: COPY_PAUSED,
      hint: HINT_UNREACHABLE,
    });
    expect(item(two).receipt).toEqual(item(one).receipt);
    r.broker.offline = false;
    await r.run(60_000);
    await r.settle();
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("is told of a change without asking", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "part_invalid";
    const { one, two } = await pair(r);
    expect(item(two).receipt.hint).toBe(HINT_STUCK);
    r.broker.presignRefusal = null;
    await one.tryNow();
    await r.settle();
    await r.pause();
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("lists a file the sending tab cannot send", async () => {
    const r = rig();
    const { wavPath, wav } = await seedKeeper(r.sink);
    const changed = wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await r.sink.write(wavPath, changed);
    const { one, two } = await pair(r);
    expect(item(two)).toEqual(item(one));
  });
});

describe("what leaves the device", () => {
  it("carries no plaintext, content key, secret or identity", async () => {
    const r = rig();
    const { wav, fileSha256 } = await seedKeeper(r.sink, {
      pcmLength: TWO_PARTS,
    });
    const inbox = r.client();
    await openAndAccept(inbox);
    const keys: string[] = [];
    const freeze = inbox.store.freeze.bind(inbox.store);
    inbox.store.freeze = async (input, replaces, nowMs) => {
      keys.push(toHex(input.sealing.ck));
      return freeze(input, replaces, nowMs);
    };
    await inbox.start();
    await r.settle();
    const sent: Uint8Array[] = [];
    let text = "";
    const visit = (value: unknown): void => {
      if (value instanceof Uint8Array) sent.push(value);
      else if (typeof value === "string") text += value;
      else if (value && typeof value === "object") {
        Object.values(value).forEach(visit);
      }
    };
    for (const entry of r.broker.log) visit(entry.values);
    const haystack = sent.map(toHex).join("|") + text;
    const needles = [
      ...[0, 44, 1000, PCM_PART_BYTES].map((at) =>
        toHex(wav.subarray(44 + at, 44 + at + 32)),
      ),
      ...keys,
      toHex(LINK.linkSecret),
      fileSha256,
      toHex(sha256(wav.subarray(44, 44 + PCM_PART_BYTES))),
      toHex(sha256(wav.subarray(44 + PCM_PART_BYTES))),
      ...[SESSION, PARTICIPANT, "usb-mic_1"].flatMap((word) => [
        word,
        toHex(new TextEncoder().encode(word)),
      ]),
    ];
    expect(keys).toHaveLength(1);
    expect(sent.length).toBeGreaterThan(5);
    for (const needle of needles) expect(haystack).not.toContain(needle);
  });
});
