import { afterEach, describe, expect, it } from "vitest";
import { hostRoomKeys, type KeyStore } from "../e2ee/hostRoomKeys";
import type { RoomKeySink, Schedule } from "../e2ee/roomKeys";
import { newLinkSecret } from "../e2ee/roomKeyWrap";
import { emitRecordE2ee, type RecordE2ee } from "./e2eeBus";
import {
  HELLO_KEEPALIVE_MS,
  HELLO_RETRY_MS,
  type LiveKeys,
  startLiveKeys,
} from "./liveKeys";

const store: KeyStore = {
  get: async () => undefined,
  set: async () => undefined,
};

const flush = async () => {
  for (let i = 0; i < 30; i += 1) await new Promise((r) => setTimeout(r, 0));
};

function fakeTime() {
  let timers: Array<{ due: number; fn: () => void }> = [];
  let now = 0;
  const schedule: Schedule = (fn, ms) => {
    const t = { due: now + ms, fn };
    timers.push(t);
    return () => {
      timers = timers.filter((x) => x !== t);
    };
  };
  const advance = async (ms: number) => {
    const until = now + ms;
    for (;;) {
      const next = timers
        .filter((t) => t.due <= until)
        .sort((a, b) => a.due - b.due)[0];
      if (!next) break;
      timers = timers.filter((t) => t !== next);
      now = next.due;
      next.fn();
      await flush();
    }
    now = until;
  };
  return { schedule, advance };
}

function sink() {
  const log: string[] = [];
  const s: RoomKeySink = {
    addRoomKey: async (e) => {
      log.push(`add ${e}`);
    },
    setSendEpoch: async (e) => {
      log.push(`send ${e}`);
    },
    dropEpoch: async (e) => {
      log.push(`drop ${e}`);
    },
  };
  return { sink: s, log };
}

const running: LiveKeys[] = [];
afterEach(() => {
  for (const k of running.splice(0)) k.stop();
});

let rooms = 0;
const AT_500 = Date.UTC(2026, 0, 1) + 500_000;

/** A host and one person, their messages carried as the record socket would. */
async function room(roomId = `s_${++rooms}`, personSecret?: Uint8Array) {
  const time = fakeTime();
  const keys = await hostRoomKeys(roomId, store);
  const errors: unknown[] = [];
  const linkKeys: Array<[string, boolean]> = [];
  const hostSide = sink();
  const personSide = sink();
  const sent: Array<Record<string, unknown>> = [];
  const startHost = () =>
    startLiveKeys({
      setup: { role: "host", roomId, keys },
      nowMs: () => AT_500,
      localId: "p_host",
      sink: hostSide.sink,
      send: (payload) => {
        sent.push(payload);
        emitRecordE2ee({
          type: "E2ee",
          from: "p_host",
          to: String(payload.to),
          kind: "key",
          wrapped: payload.wrapped as Record<string, unknown>,
        });
        return true;
      },
      onError: (e) => errors.push(e),
      onLinkKeys: (id, ok) => linkKeys.push([id, ok]),
      schedule: time.schedule,
    });
  const host = startHost();
  running.push(host);
  host.syncPeers(["p_ava"]);
  await flush();
  const person = startLiveKeys({
    setup: {
      role: "person",
      roomId,
      hostFingerprint: keys.fingerprint,
      linkSecret: personSecret ?? keys.linkSecret,
    },
    localId: "p_ava",
    sink: personSide.sink,
    send: (payload) => {
      sent.push(payload);
      emitRecordE2ee({
        type: "E2ee",
        from: "p_ava",
        to: "p_host",
        kind: "hello",
        public_key: String(payload.public_key),
        proof: String(payload.proof),
      } as RecordE2ee);
      return true;
    },
    onError: (e) => errors.push(e),
    schedule: time.schedule,
  });
  running.push(person);
  await flush();
  return {
    host,
    person,
    hostSide,
    personSide,
    sent,
    errors,
    linkKeys,
    time,
    startHost,
  };
}

describe("the key exchange beside the media server connection (#6557)", () => {
  it("a person says hello, gets the host's key and sends under it", async () => {
    const { hostSide, personSide, sent, errors } = await room();
    expect(hostSide.log).toEqual(["add 500", "send 500"]);
    expect(personSide.log).toEqual(["add 500", "send 500"]);
    expect(sent.map((p) => p.kind)).toEqual(["hello", "key"]);
    expect(errors).toEqual([]);
  });

  it("keeps saying hello: quickly until a key, then every few seconds", async () => {
    const { sent, time } = await room();
    const hellos = () => sent.filter((p) => p.kind === "hello").length;
    expect(hellos()).toBe(1);
    await time.advance(HELLO_RETRY_MS);
    expect(hellos()).toBe(1); // a key came, so the slower pace
    await time.advance(HELLO_KEEPALIVE_MS - HELLO_RETRY_MS);
    expect(hellos()).toBe(2);
  });

  it("someone gone from the room makes the host start a new key, and their next hello brings them back", async () => {
    const { host, hostSide, personSide, time } = await room();
    host.syncPeers([]);
    await flush();
    await time.advance(2_000);
    expect(hostSide.log).toContain("add 501");
    expect(personSide.log).not.toContain("add 501");
    // Listed again (a reconnect): their next hello brings them back.
    host.syncPeers(["p_ava"]);
    await time.advance(HELLO_KEEPALIVE_MS);
    expect(personSide.log).toContain("add 501");
  });

  it("ignores messages that aren't for it", async () => {
    const { personSide, errors } = await room();
    emitRecordE2ee({
      type: "E2ee",
      from: "p_bea",
      to: "p_ava",
      kind: "key",
      wrapped: {},
    });
    await flush();
    expect(personSide.log).toEqual(["add 500", "send 500"]);
    expect(errors).toEqual([]);
  });

  it("a rebuilt host connection starts above the last epoch, never at it", async () => {
    const { host, hostSide, personSide, time, startHost } = await room();
    host.syncPeers([]);
    await flush();
    await time.advance(2_000);
    expect(hostSide.log).toContain("add 501");
    host.stop();
    // The same clock reading: a fresh start would be 500 again.
    const again = startHost();
    running.push(again);
    again.syncPeers(["p_ava"]);
    await flush();
    await time.advance(HELLO_KEEPALIVE_MS);
    expect(hostSide.log).toContain("add 502");
    expect(personSide.log).toContain("add 502");
  });

  it("a hello from someone the room doesn't list is not sealed", async () => {
    const { host, sent, time } = await room();
    host.syncPeers([]);
    const keysBefore = sent.filter((p) => p.kind === "key").length;
    await time.advance(HELLO_KEEPALIVE_MS * 2);
    expect(sent.filter((p) => p.kind === "key").length).toBe(keysBefore);
  });

  it("a link secret that can't be used is reported once and stops the hellos", async () => {
    const errors: unknown[] = [];
    const sent: unknown[] = [];
    const time = fakeTime();
    const person = startLiveKeys({
      setup: {
        role: "person",
        roomId: "s_bad",
        hostFingerprint: "x".repeat(43),
        linkSecret: null as unknown as Uint8Array,
      },
      localId: "p_ava",
      sink: sink().sink,
      send: (p) => {
        sent.push(p);
        return true;
      },
      onError: (e) => errors.push(e),
      schedule: time.schedule,
    });
    running.push(person);
    await flush();
    await time.advance(HELLO_KEEPALIVE_MS * 3);
    expect(errors).toHaveLength(1);
    expect(sent).toEqual([]);
  });

  it("tells the host whose link has the room's keys", async () => {
    const { linkKeys, errors } = await room();
    expect(linkKeys).toEqual([["p_ava", true]]);
    expect(errors).toEqual([]);
  });

  it("an old link is that person's alone: the host is told, and nothing fails", async () => {
    const { linkKeys, personSide, errors, time } = await room(
      undefined,
      newLinkSecret(),
    );
    expect(linkKeys).toEqual([["p_ava", false]]);
    expect(personSide.log).toEqual([]);
    expect(errors).toEqual([]);
    await time.advance(HELLO_RETRY_MS);
    expect(linkKeys.every(([, ok]) => !ok)).toBe(true);
  });

  it("tells the host nothing once stopped", async () => {
    const { host, linkKeys, time } = await room(undefined, newLinkSecret());
    host.stop();
    const before = linkKeys.length;
    await time.advance(HELLO_KEEPALIVE_MS * 2);
    expect(linkKeys.length).toBe(before);
  });

  it("stops saying hello once stopped", async () => {
    const { person, sent, time } = await room();
    person.stop();
    const before = sent.length;
    await time.advance(HELLO_KEEPALIVE_MS * 3);
    expect(sent.length).toBe(before);
  });
});

describe("a person whose page can't hear the room (#6557)", () => {
  const cant = (
    from: string,
    reason: "unsupported" | "no-link-keys",
    to = "p_host",
  ): RecordE2ee => ({ type: "E2ee", from, to, kind: "cant", reason });

  async function host() {
    const keys = await hostRoomKeys(`s_${++rooms}`, store);
    const heard: Array<[string, string]> = [];
    const keysRun = startLiveKeys({
      setup: { role: "host", roomId: `s_${rooms}`, keys },
      nowMs: () => AT_500,
      localId: "p_host",
      sink: sink().sink,
      send: () => true,
      onError: () => undefined,
      onCantHear: (id, reason) => heard.push([id, reason]),
      schedule: fakeTime().schedule,
    });
    running.push(keysRun);
    keysRun.syncPeers(["p_ava"]);
    await flush();
    return { keysRun, heard };
  }

  it("tells the host who can't hear it, and why", async () => {
    const { heard } = await host();
    emitRecordE2ee(cant("p_ava", "unsupported"));
    emitRecordE2ee(cant("p_ava", "no-link-keys"));
    expect(heard).toEqual([
      ["p_ava", "unsupported"],
      ["p_ava", "no-link-keys"],
    ]);
  });

  it("hears only someone the room lists, saying it to the host", async () => {
    const { heard } = await host();
    emitRecordE2ee(cant("p_zed", "unsupported"));
    emitRecordE2ee(cant("p_ava", "unsupported", "p_bea"));
    expect(heard).toEqual([]);
  });

  it("tells the host nothing once stopped", async () => {
    const { keysRun, heard } = await host();
    keysRun.stop();
    emitRecordE2ee(cant("p_ava", "unsupported"));
    expect(heard).toEqual([]);
  });
});
