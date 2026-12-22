import { describe, expect, it } from "vitest";
import { FakeClock } from "../../test/inbox/fakeClock";
import {
  backoffMs,
  browserSignals,
  createWakeGate,
  deadline,
  isDue,
  MAX_WAIT_MS,
  WAKE_MIN_GAP_MS,
} from "./schedule";

describe("backoff", () => {
  const full = () => 1;

  it.each([
    ["unreachable", 1000, 60_000],
    ["temporary", 1000, 60_000],
    ["paused", 60_000, 900_000],
    ["poll", 30_000, 300_000],
  ] as const)("doubles %s from its base to its cap", (kind, base, cap) => {
    expect(backoffMs(kind, 0, full)).toBe(base);
    expect(backoffMs(kind, 1, full)).toBe(base * 2);
    expect(backoffMs(kind, 40, full)).toBe(cap);
  });

  it("jitters retries from half to all of the ceiling, never polls", () => {
    expect(backoffMs("unreachable", 3, () => 0.5)).toBe(6000);
    expect(backoffMs("temporary", 3, () => 0)).toBe(4000);
    expect(backoffMs("withdraw", 40, () => 1)).toBe(MAX_WAIT_MS);
    expect(backoffMs("paused", 0, () => 0)).toBe(60_000);
    expect(backoffMs("poll", 0, () => 0)).toBe(30_000);
    expect(backoffMs("slowPoll", 0, () => 0)).toBe(MAX_WAIT_MS);
  });

  it("honors a longer retry-after", () => {
    expect(backoffMs("unreachable", 0, full, 9000)).toBe(9000);
    expect(backoffMs("unreachable", 5, full, 9000)).toBe(32_000);
  });
});

describe("deadlines", () => {
  it("is due when passed, or further off than it could have been set", () => {
    const clock = new FakeClock();
    const wait = deadline(clock, "temporary", 0, () => 1);
    expect(isDue(wait, clock.now())).toBe(false);
    expect(isDue(wait, clock.now() + 1000)).toBe(true);
    expect(isDue(wait, clock.now() - 60_000)).toBe(true);
    expect(isDue(null, 0)).toBe(true);
  });
});

describe("waking early", () => {
  it("runs one wake at once and the next at the end of the gap", () => {
    const clock = new FakeClock();
    let ran = 0;
    const gate = createWakeGate(clock, () => {
      ran += 1;
    });
    gate.request();
    gate.request();
    gate.request();
    expect(ran).toBe(1);
    expect(gate.pendingAt()).toBe(clock.now() + WAKE_MIN_GAP_MS);
    clock.advance(WAKE_MIN_GAP_MS - 1);
    gate.check();
    expect(ran).toBe(1);
    clock.advance(1);
    gate.check();
    expect(ran).toBe(2);
    expect(gate.pendingAt()).toBeNull();
  });

  it("tells of the network and of the page coming back", () => {
    const view = Object.assign(new EventTarget(), {
      navigator: { onLine: true },
    });
    const page = Object.assign(new EventTarget(), {
      visibilityState: "hidden",
    });
    const { online, visible } = browserSignals(view, page);
    let network = 0;
    let shown = 0;
    const stop = [
      online.subscribe(() => {
        network += 1;
      }),
      visible.subscribe(() => {
        shown += 1;
      }),
    ];
    view.dispatchEvent(new Event("offline"));
    view.dispatchEvent(new Event("online"));
    view.dispatchEvent(new Event("pageshow"));
    page.dispatchEvent(new Event("visibilitychange"));
    expect([network, shown]).toEqual([2, 2]);
    expect([online.get(), visible.get()]).toEqual([true, false]);
    for (const undo of stop) undo();
    view.dispatchEvent(new Event("online"));
    expect(network).toBe(2);
  });
});
