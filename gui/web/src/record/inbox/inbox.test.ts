import { sha256 } from "@noble/hashes/sha2.js";
import { afterEach, describe, expect, it } from "vitest";
import { createFakeChannels } from "../../test/inbox/fakeChannel";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { createFaults, type Faults, withFaults } from "../../test/inbox/faults";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  seedRoomTone,
} from "../../test/inbox/keeperRig";
import {
  createRig,
  DISCLOSURE_SHA,
  fragmentOf,
  INBOX_SK,
  LINK,
  type Rig,
} from "../../test/inbox/rig";
import { createAttemptStore, StoreBlockedError } from "./attemptStore";
import type { GuestInbox } from "./inbox";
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

const rigs: Rig[] = [];

function rig(): Rig {
  const made = createRig();
  rigs.push(made);
  return made;
}

afterEach(() => {
  for (const made of rigs.splice(0)) made.stopAll();
});

const TWO_PARTS = PCM_PART_BYTES + 1000;

function item(inbox: GuestInbox, at = 0) {
  const found = inbox.getSnapshot().items[at];
  if (!found) throw new Error(`no item ${at}`);
  return found;
}

function attemptOf(r: Rig): string {
  const [attempt] = [...r.broker.envelopes.keys()];
  if (!attempt) throw new Error("nothing reached the broker");
  return attempt;
}

async function elapse(r: Rig, inbox: GuestInbox, ms: number) {
  r.clock.advance(ms);
  await inbox.tick();
}

function calls(r: Rig, method: string): number {
  return r.broker.log.filter((entry) => entry.method === method).length;
}

describe("sending", () => {
  it("stages a segment and room tone the host can read back", async () => {
    const r = rig();
    const { wav } = await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const tone = await seedRoomTone(r.sink);
    const inbox = await r.accepted();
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
    await inbox.tick();
    expect(r.broker.log).toEqual([]);
    expect(inbox.getSnapshot().needsAcceptance).toBe(toHex(LINK.capabilityId));
    await inbox.acceptDisclosure(
      toHex(LINK.capabilityId),
      "Sam",
      DISCLOSURE_SHA,
    );
    await inbox.tick();
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("refuses a hash that is not of the text shown", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    await inbox.openLink(fragmentOf(LINK));
    await inbox.start();
    const id = toHex(LINK.capabilityId);
    for (const [host, hash] of [
      ["Sam", "00".repeat(32)],
      ["Alex", DISCLOSURE_SHA],
    ] as const) {
      await expect(inbox.acceptDisclosure(id, host, hash)).rejects.toThrow(
        /disclosure/,
      );
    }
    await inbox.tick();
    expect(inbox.getSnapshot().needsAcceptance).toBe(id);
    expect(r.broker.log).toEqual([]);
    const shown = inbox.disclosure("Alex");
    await inbox.acceptDisclosure(id, "Alex", shown.textSha256);
    await inbox.tick();
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("sends nothing with a swapped key set before it is accepted", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await r.accepted();
    const attacker = {
      ...LINK,
      inboxPk: LINK.recoveryPk,
      recoveryPk: LINK.inboxPk,
    };
    await inbox.openLink(fragmentOf(attacker));
    await seedKeeper(r.sink, { takeIndex: 1, seed: 7 });
    const before = r.broker.envelopes.size;
    await inbox.tick();
    expect(inbox.getSnapshot().needsAcceptance).toBe(toHex(LINK.capabilityId));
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
      r.flags.capturing = capturing;
      await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
      let open = 0;
      let peak = 0;
      const put = r.broker.put.bind(r.broker);
      r.broker.put = async (url, body) => {
        open += 1;
        peak = Math.max(peak, open);
        await new Promise((resolve) => setTimeout(resolve, 50));
        open -= 1;
        return put(url, body);
      };
      await r.accepted();
      expect(peak).toBe(most);
    }
  });

  it("does not put a landed part again after an interruption", async () => {
    const r = rig();
    r.flags.capturing = true;
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      const result = await put(url, body);
      if (url.url.includes("p00000.bin")) r.broker.offline = true;
      return result;
    };
    const inbox = await r.accepted();
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    r.broker.offline = false;
    r.broker.put = put;
    await elapse(r, inbox, 60_000);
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
    r.flags.hostReachable = true;
    await seedKeeper(r.sink);
    const inbox = await r.accepted();
    expect(calls(r, "intent")).toBe(0);
    expect(calls(r, "put")).toBe(0);
    r.flags.hostReachable = false;
    await inbox.tick();
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("releases the WAV only after a proof it can verify", async () => {
    const r = rig();
    const { wavPath, fileSha256 } = await seedKeeper(r.sink);
    const inbox = await r.accepted();
    expect(await r.sink.read(wavPath)).not.toBeNull();
    r.broker.land(attemptOf(r), Uint8Array.from(hexPairs(fileSha256)));
    await elapse(r, inbox, 30_000);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    expect(await r.sink.read(wavPath)).toBeNull();
  });
});

function hexPairs(hex: string): number[] {
  return hex.match(/../g)?.map((pair) => Number.parseInt(pair, 16)) ?? [];
}

describe("a file that cannot be sent", () => {
  it("is listed as waiting for the host, and nothing is sent", async () => {
    const r = rig();
    const { wavPath, wav } = await seedKeeper(r.sink);
    const changed = wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await r.sink.write(wavPath, changed);
    const inbox = await r.accepted();
    expect(item(inbox).receipt).toMatchObject({
      phase: "free_path",
      hint: HINT_STUCK,
      offersLocalSave: true,
      offersRetry: false,
    });
    expect(r.broker.log).toEqual([]);
  });
});

describe("an unreachable broker", () => {
  it("changes nothing for nine seconds, then reads paused, then recovers", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    r.broker.offline = true;
    const inbox = await r.accepted();
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    await elapse(r, inbox, 9000);
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    await elapse(r, inbox, 2000);
    expect(item(inbox).receipt).toMatchObject({
      text: COPY_PAUSED,
      hint: HINT_UNREACHABLE,
      offersRetry: false,
    });
    r.broker.offline = false;
    await elapse(r, inbox, 60_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("reads paused at once when the browser is offline", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    r.flags.online = false;
    const inbox = await r.accepted();
    expect(item(inbox).receipt.text).toBe(COPY_PAUSED);
  });

  it("keeps a staged receipt and verifies Saved again", async () => {
    const r = rig();
    const { fileSha256 } = await seedKeeper(r.sink);
    const inbox = await r.accepted();
    r.broker.offline = true;
    await elapse(r, inbox, 30_000);
    await elapse(r, inbox, 20_000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    r.broker.offline = false;
    r.broker.land(attemptOf(r), Uint8Array.from(hexPairs(fileSha256)));
    await elapse(r, inbox, 300_000);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    inbox.stop();
    r.broker.offline = true;
    const again = r.client();
    await again.start();
    await again.tick();
    expect(item(again).receipt.text).toBe(COPY_SAVED);
  });
});

describe("refusals", () => {
  it("resumes a paused upload by itself once the link is renewed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.entitlement = { reason: "not_paid", capacity_bytes: 0 };
    const inbox = await r.accepted();
    expect(calls(r, "intent")).toBe(1);
    await elapse(r, inbox, 59_000);
    expect(calls(r, "intent")).toBe(1);
    r.broker.entitlement = { reason: "ok", capacity_bytes: 10 ** 12 };
    await elapse(r, inbox, 1000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("sends a stuck upload again only when asked", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "part_invalid";
    const inbox = await r.accepted();
    expect(item(inbox).receipt).toMatchObject({
      phase: "paused",
      hint: HINT_STUCK,
    });
    const before = r.broker.log.length;
    await elapse(r, inbox, 24 * 3_600_000);
    r.wake();
    await inbox.tick();
    expect(r.broker.log).toHaveLength(before);
    r.broker.presignRefusal = null;
    await inbox.tryNow();
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("backs off instead of looping when a put says it already exists", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "exists";
    const inbox = await r.accepted();
    expect(calls(r, "complete")).toBe(1);
    expect(calls(r, "put")).toBe(2);
    r.broker.putAnswer = null;
    await elapse(r, inbox, 1000);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("presigns again at once when a url expired, then backs off", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "expired";
    await r.accepted();
    expect(calls(r, "presign")).toBe(2);
    expect(calls(r, "put")).toBe(2);
  });

  it("waits for Send again after a close", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await r.accepted();
    r.broker.host(attemptOf(r), { type: "host_refused", kind: "bad_digest" });
    await elapse(r, inbox, 30_000);
    expect(item(inbox).receipt.offersRetry).toBe(true);
    const before = r.broker.envelopes.size;
    await elapse(r, inbox, 3_600_000);
    expect(r.broker.envelopes.size).toBe(before);
    await inbox.sendAgain(item(inbox).segmentKey);
    expect(r.broker.envelopes.size).toBe(before + 1);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("starts again under a newly accepted link, but not for live files", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    await seedKeeper(r.sink, { takeIndex: 1, seed: 7 });
    const inbox = await r.accepted();
    const [first] = [...r.broker.envelopes.keys()];
    r.broker.host(first as string, {
      type: "key_retired",
      key_id: toHex(sha256(LINK.inboxPk).slice(0, 8)),
    });
    await elapse(r, inbox, 30_000);
    const renewed = {
      ...LINK,
      capabilityId: new Uint8Array(16).fill(5),
      linkSecret: new Uint8Array(32).fill(6),
    };
    r.broker.register(renewed);
    await inbox.openLink(fragmentOf(renewed));
    await inbox.acceptDisclosure(
      toHex(renewed.capabilityId),
      "Sam",
      DISCLOSURE_SHA,
    );
    await inbox.tick();
    expect(r.broker.envelopes.size).toBe(3);
  });
});

describe("withdrawing", () => {
  it("shows Withdrawn only once the broker says so", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await r.accepted();
    r.broker.offline = true;
    await inbox.withdraw(0);
    expect(item(inbox)).toMatchObject({ withdrawPending: true });
    expect(item(inbox).receipt.text).not.toBe(COPY_WITHDRAWN);
    r.broker.offline = false;
    await elapse(r, inbox, 60_000);
    expect(item(inbox)).toMatchObject({ withdrawPending: false });
    expect(item(inbox).receipt.text).toBe(COPY_WITHDRAWN);
    await seedKeeper(r.sink, { takeIndex: 0, segmentIndex: 1, seed: 3 });
    await inbox.tick();
    expect(r.broker.envelopes.size).toBe(1);
  });
});

describe("tabs", () => {
  it("lets one client send and hands over when it closes", async () => {
    const r = rig();
    const locks = new FakeLocks();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const one = await r.accepted({ locks });
    const two = r.client({ locks });
    await two.start();
    await two.tick();
    const sends = r.broker.log.length;
    await elapse(r, two, 0);
    expect(r.broker.log).toHaveLength(sends);
    r.broker.offline = false;
    one.stop();
    await elapse(r, two, 60_000);
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
    expect(r.broker.envelopes.size).toBe(1);
  });

  it("stays safe with no lock manager: identical bytes, one record", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: TWO_PARTS });
    const one = r.client();
    await one.openLink(fragmentOf(LINK));
    await one.acceptDisclosure(toHex(LINK.capabilityId), "Sam", DISCLOSURE_SHA);
    const two = r.client();
    await Promise.all([one.start(), two.start()]);
    await Promise.all([one.tick(), two.tick()]);
    await elapse(r, one, 60_000);
    await two.tick();
    expect(r.broker.envelopes.size).toBe(1);
    expect(await one.store.all()).toHaveLength(1);
    expect(r.broker.view(attemptOf(r))).toEqual({ kind: "staged" });
  });
});

describe("a waiting tab", () => {
  const pair = async (r: Rig) => {
    const locks = new FakeLocks();
    const channel = createFakeChannels();
    const one = await r.accepted({ locks, channel: channel() });
    const two = r.client({ locks, channel: channel() });
    await two.start();
    await two.tick();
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
    await elapse(r, one, 60_000);
    await two.tick();
    expect(item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
  });

  it("says unreachable when the sending tab does, and recovers", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const { one, two } = await pair(r);
    expect(item(two).receipt.text).toBe(COPY_UPLOADING);
    await elapse(r, one, 11_000);
    await two.tick();
    expect(item(two).receipt).toMatchObject({
      text: COPY_PAUSED,
      hint: HINT_UNREACHABLE,
    });
    expect(item(two).receipt).toEqual(item(one).receipt);
    r.broker.offline = false;
    await elapse(r, one, 60_000);
    await two.tick();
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
    await expect.poll(() => item(two).receipt.text).toBe(COPY_WAITING_PICKUP);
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
    await inbox.openLink(fragmentOf(LINK));
    await inbox.acceptDisclosure(
      toHex(LINK.capabilityId),
      "Sam",
      DISCLOSURE_SHA,
    );
    const keys: string[] = [];
    const freeze = inbox.store.freeze.bind(inbox.store);
    inbox.store.freeze = async (input, replaces) => {
      keys.push(toHex(input.sealing.ck));
      return freeze(input, replaces);
    };
    await inbox.start();
    await inbox.tick();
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

describe("faults", () => {
  const sweep = async (at: number, when: "before" | "after") => {
    const r = rig();
    const { wav } = await seedKeeper(r.sink);
    const faults: Faults = createFaults(at, when);
    const unreachable = { kind: "unreachable", retryAfterMs: null };
    const wrap = () => ({
      broker: withFaults(
        r.broker,
        faults,
        ["intent", "presign", "put", "complete", "status"],
        (name) => {
          if (name === "put") return "failed";
          return name === "status" ? [unreachable] : unreachable;
        },
      ),
      sink: withFaults(r.sink, faults, ["read", "readBlob"], () => {
        throw new DOMException("locked", "NoModificationAllowedError");
      }),
      store: withFaults(
        createAttemptStore(r.factory),
        faults,
        [
          "links",
          "current",
          "freeze",
          "get",
          "all",
          "mutate",
          "status",
          "putStatus",
        ],
        () => {
          throw new StoreBlockedError();
        },
      ),
    });
    const setup = r.client();
    await setup.openLink(fragmentOf(LINK));
    await setup.acceptDisclosure(
      toHex(LINK.capabilityId),
      "Sam",
      DISCLOSURE_SHA,
    );
    const first = r.client(wrap());
    await first.start();
    await first.tick();
    first.stop();
    const second = r.client(wrap());
    await second.start();
    for (let round = 0; round < 4; round += 1) {
      await elapse(r, second, 60_000);
    }
    second.stop();
    const label = `fault ${at} ${when}`;
    expect(r.broker.envelopes.size, label).toBe(1);
    expect(r.broker.reservations(LINK.capabilityId), label).toBe(1);
    expect(r.broker.view(attemptOf(r)), label).toEqual({ kind: "staged" });
    expect((await r.broker.decrypt(attemptOf(r), INBOX_SK)).wav, label).toEqual(
      wav,
    );
    return faults.fired;
  };

  it.each(["before", "after"] as const)(
    "survives a fault %s the effect of every call",
    async (when) => {
      let at = 1;
      while (await sweep(at, when)) at += 1;
      expect(at).toBeGreaterThan(10);
    },
    120_000,
  );
});
