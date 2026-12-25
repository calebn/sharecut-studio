import { describe, expect, it, vi } from "vitest";
import {
  type KeyHello,
  type KeySeal,
  MIN_ROTATE_MS,
  OLD_KEY_GRACE_MS,
  RoomKeyGuest,
  RoomKeyHost,
  type RoomKeySink,
  type Schedule,
  SWITCH_DELAY_MS,
} from "./roomKeys";

// Each test does pure-JS ML-KEM work, which a busy full run can slow well past
// the 5 s default; alone the file takes about 2 s.
vi.setConfig({ testTimeout: 20_000 });

import {
  generateHostIdentity,
  hostFingerprint,
  linkAuthKey,
  newLinkSecret,
  proveExchangeKey,
  toB64u,
  wrapRoomKey,
} from "./roomKeyWrap";

/** A clock the test moves by hand. */
function fakeTime(settle: () => Promise<void>) {
  let now = 0;
  let timers: Array<{ at: number; fn: () => void }> = [];
  const schedule: Schedule = (fn, ms) => {
    const t = { at: now + ms, fn };
    timers.push(t);
    return () => {
      timers = timers.filter((x) => x !== t);
    };
  };
  const advance = async (ms: number) => {
    const until = now + ms;
    for (;;) {
      const due = timers
        .filter((t) => t.at <= until)
        .sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      timers = timers.filter((t) => t !== due);
      now = due.at;
      due.fn();
      await settle();
    }
    now = until;
  };
  return { schedule, advance, now: () => now };
}

const tick = () => new Promise<void>((r) => setTimeout(r, 0));

/** Records what a browser was told to do with its keys. */
function sink() {
  const log: string[] = [];
  const keys = new Map<number, string>();
  const s: RoomKeySink = {
    addRoomKey: async (epoch, key) => {
      keys.set(epoch, Array.from(key).join(","));
      log.push(`add ${epoch}`);
    },
    setSendEpoch: async (epoch) => {
      log.push(`send ${epoch}`);
    },
    dropEpoch: async (epoch) => {
      log.push(`drop ${epoch}`);
    },
  };
  return { sink: s, log, keys };
}

/** A seal for `target` that waits until released (or fails, with `fail`). */
function gatedWrap(target: string, fail = false) {
  let release: () => void = () => undefined;
  const opened = new Promise<void>((r) => {
    release = r;
  });
  let reached: () => void = () => undefined;
  const hit = new Promise<void>((r) => {
    reached = r;
  });
  const wrap: typeof wrapRoomKey = async (...args) => {
    if (args[3].participantId === target) {
      reached();
      await opened;
      if (fail) throw new Error("couldn't seal");
    }
    return wrapRoomKey(...args);
  };
  return { wrap, hit, release };
}

async function room(wrap?: typeof wrapRoomKey) {
  const time = fakeTime(() => settle());
  const identity = await generateHostIdentity();
  const linkSecret = newLinkSecret();
  const authKey = await linkAuthKey(linkSecret);
  const fingerprint = await hostFingerprint(identity.publicKey);
  const errors: unknown[] = [];
  const badHellos: string[] = [];
  const goodHellos: string[] = [];
  const hostSide = sink();
  const guests = new Map<string, RoomKeyGuest>();
  const hellos = new Map<string, KeyHello>();
  const seals: Array<[string, KeySeal]> = [];
  const host = new RoomKeyHost({
    roomId: "room_1",
    identity,
    authKey,
    sink: hostSide.sink,
    sendTo: (id, msg: KeySeal) => {
      seals.push([id, msg]);
      void guests.get(id)?.onKey(JSON.parse(JSON.stringify(msg)));
    },
    onError: (e) => errors.push(e),
    onBadHello: (id) => badHellos.push(id),
    onGoodHello: (id) => goodHellos.push(id),
    schedule: time.schedule,
    now: time.now,
    wrap,
  });
  const settle = async () => {
    await host.onHello("", null);
    await Promise.all([...guests.values()].map((g) => g.onKey(null)));
    await tick();
  };
  const join = async (participantId: string, key = authKey) => {
    const side = sink();
    const guest = new RoomKeyGuest({
      roomId: "room_1",
      participantId,
      hostFingerprint: fingerprint,
      authKey: key,
      sink: side.sink,
      send: (msg: KeyHello) => {
        hellos.set(participantId, msg);
        void host.onHello(participantId, JSON.parse(JSON.stringify(msg)));
      },
      onError: (e) => errors.push(e),
      schedule: time.schedule,
    });
    guests.set(participantId, guest);
    await guest.hello();
    await settle();
    return { guest, ...side };
  };
  return {
    host,
    hostSide,
    join,
    settle,
    time,
    errors,
    badHellos,
    goodHellos,
    guests,
    hellos,
    seals,
    authKey,
    fingerprint,
  };
}

describe("room keys through the host (#6557)", () => {
  it("a person who proves their key gets the room key and sends under it at once", async () => {
    const { host, hostSide, join, errors } = await room();
    await host.start();
    expect(hostSide.log).toEqual(["add 1", "send 1"]);
    const ava = await join("p_ava");
    expect(ava.log).toEqual(["add 1", "send 1"]);
    expect(ava.keys.get(1)).toBe(hostSide.keys.get(1));
    expect(errors).toEqual([]);
  });

  it("someone without the link secret is never sealed a key", async () => {
    const { host, join, errors, badHellos, goodHellos } = await room();
    await host.start();
    const stranger = await join("p_eve", await linkAuthKey(newLinkSecret()));
    expect(stranger.log).toEqual([]);
    // Theirs alone: told apart, never a failure of the host's room.
    expect(badHellos).toEqual(["p_eve"]);
    expect(goodHellos).toEqual([]);
    expect(errors).toEqual([]);
  });

  it("a person whose hello checks out is told apart from a bad one", async () => {
    const { host, join, badHellos, goodHellos } = await room();
    await host.start();
    await join("p_ava");
    expect(goodHellos).toEqual(["p_ava"]);
    expect(badHellos).toEqual([]);
  });

  it("a hello before the first key is sealed once the key is made", async () => {
    const { host, join, settle } = await room();
    const ava = await join("p_ava");
    expect(ava.log).toEqual([]);
    await host.start();
    await settle();
    expect(ava.log).toEqual(["add 1", "send 1"]);
  });

  it("a leave starts a new key: read first, sent under after a delay, the old one dropped later", async () => {
    const { host, hostSide, join, time } = await room();
    await host.start();
    const ava = await join("p_ava");
    const bea = await join("p_bea");
    host.onLeave("p_bea");
    await time.advance(MIN_ROTATE_MS);
    expect(host.currentEpoch).toBe(2);
    expect(ava.log).toEqual(["add 1", "send 1", "add 2"]);
    expect(bea.log).toEqual(["add 1", "send 1"]); // gone, so not sealed
    expect(ava.keys.get(2)).toBe(hostSide.keys.get(2));
    await time.advance(SWITCH_DELAY_MS);
    expect(ava.log.at(-1)).toBe("send 2");
    expect(hostSide.log.at(-1)).toBe("send 2");
    await time.advance(OLD_KEY_GRACE_MS);
    expect(ava.log.at(-1)).toBe("drop 1");
    expect(hostSide.log.at(-1)).toBe("drop 1");
  });

  it("leaves close together share one rotation, spaced from the last", async () => {
    const { host, join, time } = await room();
    await host.start();
    for (const id of ["p_ava", "p_bea", "p_cai", "p_dov"]) await join(id);
    host.onLeave("p_bea");
    host.onLeave("p_cai");
    await time.advance(MIN_ROTATE_MS);
    expect(host.currentEpoch).toBe(2);
    host.onLeave("p_dov");
    await time.advance(MIN_ROTATE_MS - 1);
    expect(host.currentEpoch).toBe(2);
    await time.advance(1);
    expect(host.currentEpoch).toBe(3);
    // Leaving twice, or someone never proven, starts nothing.
    host.onLeave("p_dov");
    host.onLeave("p_zed");
    await time.advance(MIN_ROTATE_MS * 3);
    expect(host.currentEpoch).toBe(3);
  });

  it("a hello again after a reconnect gets the same key without a second switch", async () => {
    const { host, join, guests, settle } = await room();
    await host.start();
    const ava = await join("p_ava");
    await guests.get("p_ava")?.hello();
    await settle();
    expect(ava.log).toEqual(["add 1", "send 1"]);
  });

  it("a seal another host signed, or one replayed from an older epoch, doesn't open", async () => {
    const { host, join, time, errors, guests, hellos, seals, authKey } =
      await room();
    await host.start();
    const ava = await join("p_ava");
    const guest = guests.get("p_ava") as RoomKeyGuest;
    // Someone holding the link, with a signing key of their own.
    const forged: KeySeal[] = [];
    const other = new RoomKeyHost({
      roomId: "room_1",
      identity: await generateHostIdentity(),
      authKey,
      sink: sink().sink,
      sendTo: (_id, msg) => forged.push(msg),
      schedule: time.schedule,
    });
    await other.start();
    await other.onHello("p_ava", hellos.get("p_ava"));
    expect(forged).toHaveLength(1);
    await guest.onKey(forged[0]);
    expect(errors).toHaveLength(1);
    // The host's own epoch 1 seal, replayed once epoch 2 is in.
    const old = seals.find(([id]) => id === "p_ava")?.[1];
    host.onLeave("p_zed"); // never proven: no rotation
    await join("p_bea");
    host.onLeave("p_bea");
    await time.advance(MIN_ROTATE_MS);
    expect(guest.epoch).toBe(2);
    await guest.onKey(old);
    expect(errors).toHaveLength(2);
    // Malformed seals are ignored quietly.
    await guest.onKey({ type: "E2eeKey", wrapped: { epoch: "1" } });
    await guest.onKey(null);
    expect(errors).toHaveLength(2);
    expect(ava.log).toEqual(["add 1", "send 1", "add 2"]);
  });

  it("a leave while their hello is still being checked keeps them out", async () => {
    const { host, join, time, hellos, seals, settle } = await room();
    await host.start();
    await join("p_ava");
    const hello = hellos.get("p_ava");
    seals.length = 0;
    // A reconnect's hello, then the leave, before the hello is checked.
    void host.onHello("p_ava", hello);
    host.onLeave("p_ava");
    await settle();
    await time.advance(MIN_ROTATE_MS);
    expect(host.currentEpoch).toBe(2);
    expect(seals.filter(([id]) => id === "p_ava")).toEqual([]);
    // A hello after the leave brings them back.
    await host.onHello("p_ava", hello);
    expect(seals.filter(([id]) => id === "p_ava")).toHaveLength(1);
  });

  it("a hello checked across a leave tells nothing, good or bad", async () => {
    const { host, join, hellos, badHellos, goodHellos, settle } = await room();
    // Full length, so it passes the parser, but with no valid proof.
    const forged = {
      type: "E2eeHello",
      public_key: `${"A".repeat(87)}.${toB64u(new Uint8Array(1184))}`,
      proof: "y",
    };
    await host.start();
    await join("p_ava");
    goodHellos.length = 0;
    void host.onHello("p_ava", hellos.get("p_ava"));
    host.onLeave("p_ava");
    void host.onHello("p_eve", forged);
    host.onLeave("p_eve");
    await settle();
    expect(goodHellos).toEqual([]);
    expect(badHellos).toEqual([]);
    // The same bad hello with no leave is told.
    await host.onHello("p_eve", forged);
    expect(badHellos).toEqual(["p_eve"]);
  });

  it("a proven key that isn't a real point is refused, and rotations go on", async () => {
    const { host, hostSide, join, time, errors, badHellos, authKey } =
      await room();
    await host.start();
    await join("p_bea");
    // Full length, so it passes the parser, but no point on the curve.
    const bad = `${"A".repeat(87)}.${toB64u(new Uint8Array(1184))}`;
    const proof = await proveExchangeKey(
      bad,
      { roomId: "room_1", participantId: "p_eve" },
      authKey,
    );
    await host.onHello("p_eve", { type: "E2eeHello", public_key: bad, proof });
    expect(badHellos).toEqual(["p_eve"]);
    expect(errors).toEqual([]);
    host.onLeave("p_bea");
    await time.advance(MIN_ROTATE_MS + SWITCH_DELAY_MS);
    expect(hostSide.log).toContain("send 2");
  });

  it("stopping while a seal is being made sends nothing", async () => {
    const gate = gatedWrap("p_ava");
    const { host, hostSide, join, seals, settle } = await room(gate.wrap);
    await host.start();
    void join("p_ava");
    await gate.hit;
    host.stop();
    gate.release();
    await settle();
    expect(seals).toEqual([]);
    expect(hostSide.log).toEqual(["add 1", "send 1"]);
  });

  it("someone who leaves while their seal is being made never gets it", async () => {
    const gate = gatedWrap("p_ava");
    const { host, join, seals, settle } = await room(gate.wrap);
    await host.start();
    void join("p_ava");
    await gate.hit;
    host.onLeave("p_ava");
    gate.release();
    await settle();
    expect(seals.filter(([id]) => id === "p_ava")).toEqual([]);
  });

  it("a seal that fails drops that person and the host still switches", async () => {
    const gate = gatedWrap("p_eve", true);
    const { host, hostSide, join, time, errors, seals } = await room(gate.wrap);
    gate.release();
    await host.start();
    await join("p_bea");
    await join("p_eve");
    expect(errors).toHaveLength(1);
    await join("p_cai");
    host.onLeave("p_bea");
    await time.advance(MIN_ROTATE_MS + SWITCH_DELAY_MS);
    expect(hostSide.log).toContain("send 2");
    expect(seals.filter(([id]) => id === "p_cai")).toHaveLength(2);
    expect(seals.filter(([id]) => id === "p_eve")).toEqual([]);
  });

  it("a first key made while stopping is never sent under", async () => {
    const { host, hostSide, settle } = await room();
    const started = host.start();
    host.stop();
    await started;
    await settle();
    expect(hostSide.log).toEqual([]);
  });

  it("a key the browser couldn't take is taken when the host sends it again", async () => {
    const { host, guests, authKey, fingerprint, settle } = await room();
    await host.start();
    // A browser for the same seat whose sink fails once.
    let failOnce = true;
    const taken: string[] = [];
    const flaky = new RoomKeyGuest({
      roomId: "room_1",
      participantId: "p_cai",
      hostFingerprint: fingerprint,
      authKey,
      sink: {
        addRoomKey: async (epoch) => {
          if (failOnce) {
            failOnce = false;
            throw new Error("not now");
          }
          taken.push(`add ${epoch}`);
        },
        setSendEpoch: async (epoch) => {
          taken.push(`send ${epoch}`);
        },
        dropEpoch: async () => undefined,
      },
      send: (msg) => {
        void host.onHello("p_cai", msg);
      },
    });
    guests.set("p_cai", flaky);
    await flaky.hello();
    await settle();
    expect(taken).toEqual([]);
    await flaky.hello();
    await settle();
    expect(taken).toEqual(["add 1", "send 1"]);
  });

  it("after stop, nothing more is sealed or switched", async () => {
    const { host, hostSide, join, time } = await room();
    await host.start();
    const ava = await join("p_ava");
    host.onLeave("p_ava");
    host.stop();
    await time.advance(MIN_ROTATE_MS * 2);
    expect(host.currentEpoch).toBe(1);
    expect(hostSide.log).toEqual(["add 1", "send 1"]);
    expect(ava.log).toEqual(["add 1", "send 1"]);
  });
});
