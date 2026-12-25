/** The guest client on an uplink of a given speed, shared by the parts in flight. */

import { describe, expect, it } from "vitest";
import { seedKeeper } from "../../test/inbox/keeperRig";
import type { Rig } from "../../test/inbox/rig";
import { openAndAccept, setupRigs, view } from "../../test/inbox/scenarios";
import type { InboxBroker, PutResult } from "./broker";
import { PCM_PART_BYTES } from "./wire";

const rig = setupRigs();
const MINUTE = 60_000;

type Flight = {
  left: number;
  deadline: number;
  finish: (result: PutResult | Promise<PutResult>) => void;
};

/** `r.broker` behind a link of `kbit`, with what each PUT was given. */
function uplink(r: Rig, kbit: number) {
  const bytesPerMs = kbit / 8;
  const flying = new Set<Flight>();
  const puts: { inFlight: number; limitMs: number }[] = [];
  const net = { fails: 0 };
  let last = r.clock.now();
  let timer: unknown;

  const move = () => {
    const now = r.clock.now();
    for (const flight of flying) {
      flight.left -= ((now - last) * bytesPerMs) / flying.size;
    }
    last = now;
  };
  const arm = () => {
    r.clock.clearTimeout(timer);
    if (!flying.size) return;
    const soonest = Math.min(
      ...[...flying].map((flight) =>
        Math.min(
          (flight.left * flying.size) / bytesPerMs,
          flight.deadline - r.clock.now(),
        ),
      ),
    );
    timer = r.clock.setTimeout(
      () => {
        move();
        for (const flight of [...flying]) {
          const arrived = flight.left < 1;
          if (!arrived && r.clock.now() < flight.deadline) continue;
          flying.delete(flight);
          flight.finish("failed");
        }
        arm();
      },
      Math.max(0, Math.ceil(soonest)),
    );
  };

  const put: InboxBroker["put"] = (url, body, limitMs, signal) => {
    puts.push({ inFlight: flying.size + 1, limitMs });
    if (net.fails > 0) {
      net.fails -= 1;
      return Promise.resolve("failed");
    }
    return new Promise((resolve) => {
      move();
      const flight: Flight = {
        left: body.length,
        deadline: r.clock.now() + limitMs,
        finish: () =>
          resolve(flight.left < 1 ? r.broker.put(url, body) : "failed"),
      };
      flying.add(flight);
      signal.addEventListener("abort", () => {
        if (!flying.has(flight)) return;
        move();
        flying.delete(flight);
        arm();
        resolve("failed");
      });
      arm();
    });
  };
  const broker: InboxBroker = Object.create(r.broker, {
    put: { value: put },
  });
  return { broker, puts, net };
}

/** `whenIdle` would wait on a PUT, so the clock is moved past it by hand. */
async function drive(r: Rig, ms: number): Promise<void> {
  const end = r.clock.now() + ms;
  for (;;) {
    await r.pause();
    const next = r.clock.nextAt();
    if (next === null || next > end) return;
    r.clock.advance(Math.max(0, next - r.clock.now()));
  }
}

async function begin(r: Rig, kbit: number, parts = 3, fails = 0) {
  await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * parts });
  const link = uplink(r, kbit);
  link.net.fails = fails;
  const inbox = r.client({ broker: link.broker });
  await openAndAccept(inbox);
  void inbox.start();
  return { ...link, inbox };
}

const most = (puts: { inFlight: number }[]) =>
  Math.max(...puts.map((put) => put.inFlight));

describe("a slow uplink", () => {
  it.each([500, 100])(
    "stages at %i kbit/s, one part at a time",
    async (kbit) => {
      const r = rig();
      const { puts } = await begin(r, kbit);
      await drive(r, 60 * MINUTE);
      expect(view(r)).toMatchObject({ kind: "staged" });
      expect(puts.slice(0, 3).map((put) => put.limitMs)).toEqual([
        120_000, 120_000, 120_000,
      ]);
      const after = puts.slice(3);
      expect(most(after)).toBe(1);
      expect(after.every((put) => put.limitMs === 300_000)).toBe(true);
    },
  );

  it("keeps three at once on a fast link", async () => {
    const r = rig();
    const { puts } = await begin(r, 5000, 6);
    await drive(r, 10 * MINUTE);
    expect(view(r)).toMatchObject({ kind: "staged" });
    expect(most(puts)).toBe(3);
    expect(puts.every((put) => put.limitMs === 120_000)).toBe(true);
  });

  it("returns to three after one quick part", async () => {
    const r = rig();
    const { puts } = await begin(r, 5000, 6, 3);
    await drive(r, 10 * MINUTE);
    expect(view(r)).toMatchObject({ kind: "staged" });
    const retried = puts.slice(3);
    expect(retried[0]).toEqual({ inFlight: 1, limitMs: 300_000 });
    expect(most(retried)).toBe(3);
  });

  it("is not assumed from an aborted PUT", async () => {
    const r = rig();
    const { puts } = await begin(r, 5000);
    await r.pause();
    expect(puts).toHaveLength(3);
    r.set({ hostReachable: true });
    await drive(r, MINUTE);
    r.set({ hostReachable: false });
    await drive(r, 10 * MINUTE);
    expect(view(r)).toMatchObject({ kind: "staged" });
    expect(most(puts.slice(3))).toBe(3);
    expect(puts.every((put) => put.limitMs === 120_000)).toBe(true);
  });

  it("sends one at a time while capturing, on the short limit", async () => {
    const r = rig();
    r.set({ capturing: true });
    const { puts } = await begin(r, 5000);
    await drive(r, 10 * MINUTE);
    expect(view(r)).toMatchObject({ kind: "staged" });
    expect(most(puts)).toBe(1);
    expect(puts.every((put) => put.limitMs === 120_000)).toBe(true);
  });
});
