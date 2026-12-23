import { describe, expect, it } from "vitest";
import { type PlanEvent, plan, type Schedule, type World } from "./plan";
import type { Attempt, LinkRecord } from "./records";
import type { FileFact } from "./source";

const link = { key: "L", accepted: { atMs: 0 } } as unknown as LinkRecord;
const newer = { key: "M", accepted: { atMs: 1 } } as unknown as LinkRecord;

function attempt(changes: Partial<Attempt> = {}): Attempt {
  return {
    headerHash: "h",
    frozen: {
      linkKey: "L",
      segmentKey: "s/p/0/0/aa",
      takeIndex: 0,
      segmentIndex: 0,
      kind: "keeper",
    } as Attempt["frozen"],
    sealing: {} as Attempt["sealing"],
    checksum: "",
    last: null,
    ended: null,
    refused: null,
    proven: false,
    terminalAtMs: null,
    ...changes,
  };
}

const staged = attempt({
  sealing: null,
  last: { attempt: "h", state: { kind: "staged" }, next: { kind: "grant" } },
});

const file: FileFact = {
  source: {
    kind: "keeper",
    takeIndex: 0,
    segmentIndex: 0,
    wavPath: "a.wav",
    joinOffsetMs: 0,
  },
  segmentKey: "s/p/0/0/aa",
  size: 100,
  version: "v",
};

const idle: Schedule = {
  retryAt: null,
  pollAt: null,
  stuck: false,
  spent: false,
};

function world(changes: Partial<World> = {}): World {
  return {
    nowMs: 1000,
    leader: true,
    visible: true,
    capturing: false,
    hostReachable: false,
    links: [link],
    linkInForce: link,
    attempts: [],
    current: new Map([["s/p/0/0/aa", "h"]]),
    files: [],
    withdrawals: new Map(),
    restarts: new Set(),
    probes: new Map([["h", "present"]]),
    lost: new Set(),
    guest: "s/p",
    schedule: () => idle,
    silent: null,
    ...changes,
  };
}

function answer(input: World, item: string) {
  const planned = plan(input);
  const effect = planned.run.find((e) => e.item === item);
  return effect
    ? { run: effect.kind }
    : planned.waits.find((w) => w.item === item);
}

const later = { retryAt: { at: 5000, cap: 60_000 } };

describe("plan", () => {
  it.each<[PlanEvent, string, Partial<World>]>([
    ["host_away", "attempt:h", { hostReachable: true, attempts: [attempt()] }],
    ["lease", "attempt:h", { leader: false, attempts: [attempt()] }],
    ["visible", "attempt:h", { visible: false, attempts: [staged] }],
    [
      "try_now",
      "attempt:h",
      { attempts: [attempt()], schedule: () => ({ ...idle, stuck: true }) },
    ],
    [
      "capture_end",
      "attempt:h",
      { capturing: true, attempts: [attempt({ proven: true })] },
    ],
    [
      "files_changed",
      "file:a.wav",
      {
        current: new Map(),
        files: [file],
        schedule: () => ({ ...idle, spent: true }),
      },
    ],
    [
      "link_accepted",
      "file:a.wav",
      { current: new Map(), files: [file], linkInForce: null },
    ],
  ])("waits for %s by name", (event, item, changes) => {
    expect(answer(world(changes), item)).toEqual({ item, on: [event] });
  });

  it("runs what is overdue and times what is not", () => {
    const input = world({ attempts: [attempt()] });
    expect(answer(input, "attempt:h")).toEqual({ run: "upload" });
    const held = world({
      attempts: [attempt()],
      schedule: () => ({ ...idle, ...later }),
    });
    expect(answer(held, "attempt:h")).toEqual({ item: "attempt:h", at: 5000 });
    const overdue = { ...held, nowMs: 5001 };
    expect(answer(overdue, "attempt:h")).toEqual({ run: "upload" });
    const backwards = { ...held, nowMs: -1_000_000 };
    expect(answer(backwards, "attempt:h")).toEqual({ run: "upload" });
  });

  it("answers every item exactly once", () => {
    const input = world({ attempts: [attempt()], files: [file] });
    const planned = plan(input);
    const items = [...planned.run, ...planned.waits].map((a) => a.item);
    expect(items.sort()).toEqual(["attempt:h", "file:a.wav", "link:L"]);
  });

  it("replaces a never reserved attempt when a newer link is in force", () => {
    const never = attempt({
      last: { attempt: "h", state: null, next: { kind: "grant" } },
    });
    const input = world({
      links: [link, newer],
      linkInForce: newer,
      attempts: [never],
      files: [file],
    });
    expect(answer(input, "file:a.wav")).toEqual({ run: "prepare" });
  });

  it("puts a withdrawal before the poll and ahead of the upload", () => {
    const withdrawals = new Map([
      ["s/p/0", { key: "s/p/0", atMs: 0, confirmed: [] }],
    ]);
    const input = world({
      visible: false,
      hostReachable: true,
      withdrawals,
      attempts: [staged],
    });
    expect(plan(input).run.map((e) => e.kind)).toEqual(["withdraw"]);
  });

  it("sends one call at a time while the broker is silent", () => {
    const other = attempt({
      headerHash: "i",
      frozen: { ...staged.frozen, segmentKey: "s/p/1/0/aa", takeIndex: 1 },
      last: staged.last,
    });
    const base = {
      attempts: [attempt(), other],
      current: new Map([
        ["s/p/0/0/aa", "h"],
        ["s/p/1/0/aa", "i"],
      ]),
    };
    const silent = {
      probeAt: null,
      after: "attempt:h",
      controlBusy: false,
      uploadBusy: false,
    };
    const turn = plan(world({ ...base, silent }));
    expect(turn.run.map((e) => e.item)).toEqual(["attempt:i"]);
    const waiting = plan(
      world({
        ...base,
        silent: { ...silent, probeAt: { at: 9000, cap: 60_000 } },
      }),
    );
    expect(waiting.run).toEqual([]);
    expect(waiting.waits).toContainEqual({ item: "attempt:h", at: 9000 });
  });
});
