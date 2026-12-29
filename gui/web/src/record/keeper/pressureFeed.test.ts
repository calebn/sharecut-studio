import { afterEach, describe, expect, it, vi } from "vitest";
import { fakePressure } from "../../test/fakePressure";
import { browserPressureParts, startPressureFeed } from "./pressureFeed";

const SETTLED = 20;

function feed(changes = true) {
  const computer = fakePressure();
  const told: string[] = [];
  const stop = startPressureFeed(computer.parts, async (reason, severity) => {
    told.push(`${reason} ${severity}`);
    return changes;
  });
  return { ...computer, told, stop };
}

afterEach(() => vi.unstubAllGlobals());

describe("startPressureFeed", () => {
  it.each<["serious" | "critical", number]>([
    ["serious", 15],
    ["critical", 6],
  ])("tells of what lasts: %s", async (level, looks) => {
    const f = feed();
    await f.pass(SETTLED);
    f.cpu(level);
    await f.pass(looks - 1);
    expect(f.told).toEqual([]);
    await f.pass(1);
    expect(f.told).toEqual([`busy ${level}`]);
  });

  it("calls it hopeless only after two critical minutes in a row", async () => {
    const f = feed(false);
    await f.pass(SETTLED);
    f.cpu("serious");
    await f.pass(600);
    f.cpu("critical");
    await f.pass(119);
    f.cpu("serious");
    await f.pass(1);
    f.cpu("critical");
    await f.pass(119);
    expect(new Set(f.told)).toEqual(new Set(["busy serious", "busy critical"]));
    await f.pass(1);
    expect(f.told.at(-1)).toBe("busy hopeless");
  });

  it("does nothing about a spike", async () => {
    const f = feed();
    await f.pass(SETTLED);
    for (let i = 0; i < 10; i += 1) {
      f.cpu("critical");
      await f.pass(5);
      f.cpu("fair");
      await f.pass(1);
    }
    expect(f.told).toEqual([]);
  });

  it("counts nothing while a start or a step settles, critical included", async () => {
    const f = feed();
    f.cpu("critical");
    await f.pass(SETTLED + 5);
    expect(f.told).toEqual([]);
    await f.pass(1);
    expect(f.told).toHaveLength(1);
    await f.pass(SETTLED + 5);
    expect(f.told).toHaveLength(1);
    await f.pass(1);
    expect(f.told).toHaveLength(2);
  });

  it("waits for a step that takes long, and settles from its end", async () => {
    const computer = fakePressure();
    let done: (changed: boolean) => void = () => undefined;
    const onPressure = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          done = resolve;
        }),
    );
    startPressureFeed(computer.parts, onPressure);
    await computer.pass(SETTLED);
    computer.cpu("critical");
    await computer.pass(60);
    expect(onPressure).toHaveBeenCalledTimes(1);
    done(true);
    await computer.pass(SETTLED);
    expect(onPressure).toHaveBeenCalledTimes(1);
    await computer.pass(6);
    expect(onPressure).toHaveBeenCalledTimes(2);
  });

  it("goes by the pictures that were lost in each second", async () => {
    const f = feed();
    f.loseFrames(8);
    await f.pass(SETTLED);
    f.loseFrames(3);
    await f.pass(14);
    expect(f.told).toEqual([]);
    await f.pass(1);
    expect(f.told).toEqual(["busy serious"]);
  });

  it("tells of a battery that runs down, and not while it charges", async () => {
    const f = feed();
    f.battery.level = 0.1;
    f.battery.charging = true;
    await f.pass(SETTLED + 30);
    expect(f.told).toEqual([]);
    f.battery.charging = false;
    await f.pass(15);
    expect(f.told).toEqual(["battery serious"]);
  });

  it("isn't held up, or helped along, by a low battery that nothing is done about", async () => {
    const f = feed(false);
    f.battery.level = 0.1;
    await f.pass(SETTLED + 14);
    f.cpu("serious");
    await f.pass(14);
    expect(new Set(f.told)).toEqual(new Set(["battery serious"]));
    await f.pass(1);
    expect(f.told.slice(-2)).toEqual(["busy serious", "battery serious"]);
  });

  it("lets go of everything once stopped", async () => {
    const f = feed();
    expect(f.watchers()).toBe(2);
    f.stop();
    expect(f.watchers()).toBe(0);
  });

  it("doesn't even look where the browser tells nothing", () => {
    const every = vi.fn(() => () => undefined);
    startPressureFeed({ every }, async () => true)();
    expect(every).not.toHaveBeenCalled();
  });
});

describe("browserPressureParts", () => {
  it("has only what this browser has", () => {
    const { every: _every, ...rest } = browserPressureParts({});
    expect(Object.values(rest)).toEqual([undefined, undefined, undefined]);
  });

  it("reads the processor's last record until it is stopped", () => {
    const disconnect = vi.fn();
    const observe = vi.fn(async () => undefined);
    let records: (list: { state: string }[]) => void = () => undefined;
    vi.stubGlobal(
      "PressureObserver",
      class {
        observe = observe;
        disconnect = disconnect;
        constructor(tell: typeof records) {
          records = tell;
        }
      },
    );
    const tell = vi.fn();
    const stop = browserPressureParts({}).watchCpu?.(tell);
    expect(observe).toHaveBeenCalledWith("cpu", { sampleInterval: 1000 });
    records([{ state: "fair" }, { state: "critical" }]);
    expect(tell.mock.calls).toEqual([["critical"]]);
    stop?.();
    expect(disconnect).toHaveBeenCalledTimes(1);
  });

  it("goes on without a processor that may not be observed", async () => {
    vi.stubGlobal(
      "PressureObserver",
      class {
        observe = async () => {
          throw new DOMException("no sensor", "NotSupportedError");
        };
        disconnect = () => undefined;
      },
    );
    browserPressureParts({}).watchCpu?.(() => undefined)();
    await Promise.resolve();
  });

  it("doesn't count pictures left out on purpose as lost", () => {
    const stats = {
      totalFrames: 100,
      deliveredFrames: 60,
      discardedFrames: 30,
    };
    expect(browserPressureParts({ stats }).frames?.()).toEqual({
      total: 70,
      lost: 10,
    });
  });

  it("asks for the battery as the navigator's own", async () => {
    const battery = { level: 0.5, charging: true };
    const nav = {
      getBattery(this: unknown) {
        return this === nav ? Promise.resolve(battery) : Promise.reject();
      },
    };
    vi.stubGlobal("navigator", nav);
    await expect(browserPressureParts({}).battery?.()).resolves.toBe(battery);
  });
});
