import { describe, expect, it } from "vitest";
import { FakeClock } from "../../test/inbox/fakeClock";
import {
  backoffMs,
  browserWakeSources,
  createWakeGate,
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

  it("applies full jitter to retries and none to polling", () => {
    expect(backoffMs("unreachable", 3, () => 0.5)).toBe(4000);
    expect(backoffMs("temporary", 3, () => 0)).toBe(0);
    expect(backoffMs("paused", 0, () => 0)).toBe(60_000);
    expect(backoffMs("poll", 0, () => 0)).toBe(30_000);
  });

  it("honors a longer retry-after", () => {
    expect(backoffMs("unreachable", 0, full, 9000)).toBe(9000);
    expect(backoffMs("unreachable", 5, full, 9000)).toBe(32_000);
  });
});

describe("waking early", () => {
  it("lets one wake through every five seconds", () => {
    const clock = new FakeClock();
    const gate = createWakeGate(clock);
    expect(gate()).toBe(true);
    expect(gate()).toBe(false);
    clock.advance(WAKE_MIN_GAP_MS - 1);
    expect(gate()).toBe(false);
    clock.advance(1);
    expect(gate()).toBe(true);
  });

  it("wakes on online, pageshow and becoming visible only", () => {
    const view = new EventTarget();
    const page = Object.assign(new EventTarget(), {
      visibilityState: "hidden",
    });
    let woken = 0;
    const stop = browserWakeSources(view, page).subscribe(() => {
      woken += 1;
    });
    view.dispatchEvent(new Event("online"));
    view.dispatchEvent(new Event("pageshow"));
    page.dispatchEvent(new Event("visibilitychange"));
    expect(woken).toBe(2);
    page.visibilityState = "visible";
    page.dispatchEvent(new Event("visibilitychange"));
    expect(woken).toBe(3);
    stop();
    view.dispatchEvent(new Event("online"));
    expect(woken).toBe(3);
  });
});
