import { waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import {
  scriptedUpload,
  statusRow,
  testUploader,
  videoSource,
} from "../../test/videoSend";
import {
  type SegmentStepOutcome,
  type UploadSegmentState,
  type UploadSource,
  VideoUploadFaultError,
} from "../upload/videoSegmentUpload";
import { videoAllowsClose, videoSendSummary } from "../videoSendStatus";
import type { SegmentOutcomeRecord } from "./videoKeeperWriterHelpers";
import {
  createVideoSendQueue,
  offersCopy,
  type SendEntry,
} from "./videoSendQueue";
import {
  createVideoUploadPacer,
  type PacerClock,
  VIDEO_UPLOAD_PART_BYTES,
} from "./videoUploadPacer";

function manualClock() {
  let next = 1;
  const timers = new Map<number, () => void>();
  const clock: PacerClock = {
    nowMs: () => 0,
    setTimer: (fn) => {
      timers.set(next, fn);
      return next++;
    },
    clearTimer: (handle) => {
      timers.delete(handle as number);
    },
  };
  const fire = () => {
    for (const [id, fn] of [...timers]) {
      timers.delete(id);
      fn();
    }
  };
  return { clock, fire, waiting: () => timers.size };
}

type Step = () => SegmentStepOutcome | Promise<SegmentStepOutcome>;

const retry = () => new VideoUploadFaultError({ kind: "retry" }, null);
const hold = (reason: "no_bucket" | "other" = "other") =>
  new VideoUploadFaultError(
    { kind: "hold", scope: "segment", reason },
    300_000,
  );
const stop = () =>
  new VideoUploadFaultError({ kind: "stop", code: "take_discarded" }, null);
const fail =
  (error: Error): Step =>
  () => {
    throw error;
  };

function setup(plan: (n: number, source: UploadSource) => Step) {
  const time = manualClock();
  const pacer = createVideoUploadPacer({
    clock: time.clock,
    preemptActiveVideo: true,
  });
  let stored = 0;
  const sources: UploadSource[] = [];
  const retryNow = vi.fn();
  let n = 0;
  const uploader = testUploader(
    (source) => {
      sources.push(source);
      return scriptedUpload(
        async () => plan(n++, source)(),
        () => stored,
      );
    },
    { retryNow },
  );
  const onChange = vi.fn();
  const queue = createVideoSendQueue({
    pacer: () => pacer,
    uploader: () => uploader,
    onChange,
  });
  const only = () => queue.entries()[0] as SendEntry & { storedBytes?: number };
  return {
    time,
    pacer,
    queue,
    only,
    sources,
    retryNow,
    onChange,
    setStored: (bytes: number) => {
      stored = bytes;
    },
  };
}

const live = () => new AbortController().signal;

function fakeRecord(events: string[] = []) {
  const record: SegmentOutcomeRecord = {
    sent: async () => {
      events.push("sent");
    },
    stopped: async (code) => {
      events.push(`stopped:${code}`);
    },
    sealed: async () => {
      events.push("sealed");
    },
    reopen: async () => videoSource(0, 0),
    reclaim: async () => "removed",
    unplaced: async (on) => {
      events.push(`unplaced:${String(on)}`);
    },
  };
  return record;
}

describe("video send queue", () => {
  it("opens, queues and counts one segment as sent", async () => {
    const h = setup(() => () => "done");
    h.queue.opened(0, 0, true);
    expect(h.queue.entries()).toEqual([
      { key: "0:0", take: 0, segment: 0, durable: true, state: "open" },
    ]);
    h.queue.add(videoSource(0, 0), null, live());
    expect(h.only().state).toBe("queued");
    await waitFor(() => expect(h.only().state).toBe("sent"));
    expect(h.only()).toMatchObject({ landed: false, bytes: 8 });
    h.queue.add(videoSource(0, 0), null, live());
    expect(h.sources).toHaveLength(1);
  });

  it("drops the open entries of a stopped runtime only", () => {
    const h = setup(() => () => "done");
    h.queue.opened(0, 0, true);
    h.queue.opened(0, 1, true);
    expect(h.queue.runtimeStopped(new Set(["0:1", "9:9"]))).toBe(true);
    expect(h.queue.entries().map((e) => e.key)).toEqual(["0:0"]);
    expect(h.queue.runtimeStopped(new Set(["0:1"]))).toBe(false);
  });

  it("says lost bytes are stopped until something can send them", async () => {
    const h = setup(() => () => "done");
    h.queue.opened(0, 0, false);
    expect(h.queue.runtimeStopped(new Set(["0:0"]), true)).toBe(true);
    expect(h.queue.entries()).toMatchObject([
      { state: "stopped", code: "unreadable", durable: false },
    ]);
    h.queue.add(videoSource(0, 0), null, new AbortController().signal);
    await waitFor(() => expect(h.queue.entries()[0]!.state).toBe("sent"));
  });

  it("keeps a segment held, with its bytes, through a failed probe", async () => {
    const h = setup((n) =>
      n === 0
        ? () => {
            h.setStored(4);
            return "more";
          }
        : n === 1
          ? fail(hold("no_bucket"))
          : n === 2
            ? fail(retry())
            : () => "done",
    );
    h.queue.add(videoSource(0, 0), null, live());
    await waitFor(() => expect(h.only().state).toBe("held"));
    expect(h.only()).toMatchObject({ reason: "no_bucket", storedBytes: 4 });
    h.time.fire();
    await waitFor(() => expect(h.time.waiting()).toBe(1));
    expect(h.only()).toMatchObject({ state: "held", reason: "no_bucket" });
    h.time.fire();
    await waitFor(() => expect(h.only().state).toBe("sent"));
  });

  it("reads five retry faults in a row as held until a good step", async () => {
    const h = setup((n) =>
      n < 4 || (n > 4 && n < 9)
        ? fail(retry())
        : n === 4
          ? () => "more"
          : n === 9
            ? fail(retry())
            : () => "done",
    );
    h.queue.add(videoSource(0, 0), null, live());
    const settle = async () => {
      await waitFor(() => expect(h.time.waiting()).toBe(1));
      h.time.fire();
    };
    for (let i = 0; i < 4; i += 1) await settle();
    await waitFor(() => expect(h.time.waiting()).toBe(1));
    expect(h.only().state).toBe("queued");
    for (let i = 0; i < 4; i += 1) {
      await waitFor(() => expect(h.time.waiting()).toBe(1));
      expect(h.only().state).toBe("queued");
      h.time.fire();
    }
    await waitFor(() => expect(h.time.waiting()).toBe(1));
    expect(h.only()).toMatchObject({ state: "held", reason: "other" });
    h.time.fire();
    await waitFor(() => expect(h.only().state).toBe("sent"));
  });

  it("does not count a preempted step as a fault", async () => {
    let audio: () => void = () => undefined;
    let preempted = 0;
    const h = setup((n) =>
      n < 6
        ? () =>
            new Promise<"done">((_resolve, reject) => {
              preempted += 1;
              audio();
              queueMicrotask(() => reject(retry()));
            })
        : () => "done",
    );
    audio = () =>
      void h.pacer.enqueue({ lane: "audio", run: async () => undefined });
    h.queue.add(videoSource(0, 0), null, live());
    const seen: string[] = [];
    h.onChange.mockImplementation(() => seen.push(h.only()?.state ?? ""));
    await waitFor(() => expect(h.only().state).toBe("sent"));
    expect(preempted).toBe(6);
    expect(seen).not.toContain("held");
  });

  it("holds a plain throw and Retry asks the uploader first, then reschedules", async () => {
    const order: string[] = [];
    const h = setup((n) =>
      n === 0 ? fail(new Error("boom")) : () => (order.push("step"), "done"),
    );
    h.retryNow.mockImplementation(() => order.push("retryNow"));
    const wake = vi.spyOn(h.pacer, "wakeRetries");
    wake.mockImplementation(() => {
      order.push("wake");
      return 0;
    });
    h.queue.add(videoSource(0, 0), null, live());
    await waitFor(() => expect(h.only().state).toBe("held"));
    h.queue.retry();
    expect(h.only().state).toBe("held");
    await waitFor(() => expect(h.only().state).toBe("sent"));
    expect(order).toEqual(["retryNow", "wake", "step"]);
  });

  it("stops a segment for good", async () => {
    const h = setup(() => fail(stop()));
    const events: string[] = [];
    h.queue.add(videoSource(0, 0), fakeRecord(events), live());
    await waitFor(() => expect(h.only().state).toBe("stopped"));
    expect(h.only()).toMatchObject({ code: "take_discarded" });
    expect(events).toEqual(["stopped:take_discarded"]);
    h.queue.retry();
    expect(h.only().state).toBe("stopped");
  });

  it("forgets everything on reset", async () => {
    const h = setup(() => fail(hold()));
    h.queue.add(videoSource(0, 0), null, live());
    await waitFor(() => expect(h.only().state).toBe("held"));
    h.queue.reset();
    expect(h.queue.entries()).toEqual([]);
    expect(h.queue.has("0:0")).toBe(false);
    expect(h.time.waiting()).toBe(0);
  });
});

describe("video send queue reconcile", () => {
  async function sent(events: string[] = []) {
    const h = setup(() => () => "done");
    const source = videoSource(0, 0);
    const record = fakeRecord(events);
    h.queue.add(source, record, live());
    await waitFor(() => expect(h.only().state).toBe("sent"));
    return { h, source, record };
  }

  it.each(["uploaded", "staged", "completing", "vanished"])(
    "leaves a %s row alone",
    async (state) => {
      const { h, source } = await sent();
      const before = h.queue.entries();
      await h.queue.reconcile([statusRow(source, state)], before);
      expect(h.only()).toBe(before[0]);
    },
  );

  it("offers a piece the host could not add until the host has it", async () => {
    const events: string[] = [];
    const { h, source } = await sent(events);
    expect(offersCopy(h.only())).toBe(false);

    await h.queue.reconcile(
      [statusRow(source, "land_failed")],
      h.queue.entries(),
    );
    expect(offersCopy(h.only())).toBe(true);
    expect(events).toEqual(["sent", "unplaced:true"]);
    expect(h.queue.reclaimable()).toEqual([]);

    await h.queue.reconcile([statusRow(source, "staged")], h.queue.entries());
    expect(offersCopy(h.only())).toBe(true);

    await h.queue.reconcile([statusRow(source, "landed")], h.queue.entries());
    expect(offersCopy(h.only())).toBe(false);
    expect(events).toEqual(["sent", "unplaced:true", "unplaced:false"]);
  });

  it("keeps offering a copy of a failed piece after the host deleted theirs", async () => {
    const { h, source } = await sent();
    // What the guest reads after a Delete: the same state, with nothing kept.
    await h.queue.reconcile(
      [statusRow(source, "land_failed")],
      h.queue.entries(),
    );
    expect(h.only().state).toBe("sent");
    expect(offersCopy(h.only())).toBe(true);
  });

  it("leaves a segment with no row alone", async () => {
    const { h } = await sent();
    const before = h.queue.entries();
    await h.queue.reconcile([], before);
    expect(h.only()).toBe(before[0]);
  });

  it("marks a landed segment and does not check it again", async () => {
    const { h, source } = await sent();
    await h.queue.reconcile([statusRow(source, "landed")], h.queue.entries());
    expect(h.only()).toMatchObject({ state: "sent", landed: true });
    await h.queue.reconcile([statusRow(source, "failed")], h.queue.entries());
    expect(h.only()).toMatchObject({ state: "sent", landed: true });
  });

  it.each(["refused", "discarded"])("writes a %s row down", async (state) => {
    const events: string[] = [];
    const { h, source } = await sent(events);
    await h.queue.reconcile([statusRow(source, state)], h.queue.entries());
    expect(h.only()).toMatchObject({ state: "stopped", code: state });
    expect(events).toEqual(["sent", `stopped:${state}`]);
  });

  it("ignores a failed row about other bytes", async () => {
    const { h, source } = await sent();
    await h.queue.reconcile(
      [statusRow(source, "failed", "b".repeat(64))],
      h.queue.entries(),
    );
    expect(h.only().state).toBe("sent");
    expect(h.sources).toHaveLength(1);
  });

  it("writes sealed before a failed segment is sent again", async () => {
    const events: string[] = [];
    const { h, source, record } = await sent(events);
    const fresh = videoSource(0, 0);
    vi.spyOn(record, "reopen").mockImplementation(async () => {
      events.push("reopen");
      return fresh;
    });
    await h.queue.reconcile([statusRow(source, "failed")], h.queue.entries());
    await waitFor(() => expect(h.sources).toHaveLength(2));
    expect(events.slice(0, 3)).toEqual(["sent", "sealed", "reopen"]);
    expect(h.sources[1]).toBe(fresh);
  });

  it("stops a failed segment whose file is short", async () => {
    const { h, source, record } = await sent();
    vi.spyOn(record, "reopen").mockResolvedValue(null);
    await h.queue.reconcile([statusRow(source, "failed")], h.queue.entries());
    expect(h.only()).toMatchObject({ state: "stopped", code: "unreadable" });
  });

  it("sends the job's own bytes again without a record", async () => {
    const h = setup(() => () => "done");
    const source = videoSource(0, 0, {}, false);
    h.queue.add(source, null, live());
    await waitFor(() => expect(h.only().state).toBe("sent"));
    await h.queue.reconcile([statusRow(source, "failed")], h.queue.entries());
    await waitFor(() => expect(h.sources).toHaveLength(2));
    expect(h.sources[1]).toBe(source);
  });

  it("lets an answer older than a resend change nothing", async () => {
    const { h, source } = await sent();
    const before = h.queue.entries();
    await h.queue.reconcile([statusRow(source, "failed")], before);
    await waitFor(() => expect(h.only().state).toBe("sent"));
    const after = h.only();
    await h.queue.reconcile([statusRow(source, "refused")], before);
    expect(h.only()).toBe(after);
  });
});

describe("video send queue reclaim", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  async function sent(withRecord = true) {
    vi.stubGlobal("navigator", { locks: commandLocks() });
    const h = setup(() => () => "done");
    const source = videoSource(0, 0);
    const record = fakeRecord();
    h.queue.add(source, withRecord ? record : null, live());
    await waitFor(() => expect(h.only().state).toBe("sent"));
    const landed = () =>
      h.queue.reconcile([statusRow(source, "landed")], h.queue.entries());
    const deps = {
      rows: async () => [statusRow(source, "landed")],
      mayRun: () => true,
      signal: live(),
    };
    return { h, source, record, landed, deps };
  }

  it("holds a device copy only with a record and a lock manager", async () => {
    const { h } = await sent();
    expect(h.only()).toMatchObject({ kept: false, device: "held" });
    const { h: bare } = await sent(false);
    expect(bare.only()).toMatchObject({ device: "fixed" });
    const old = await sent();
    vi.stubGlobal("navigator", {});
    old.h.queue.reset();
    old.h.queue.add(videoSource(0, 0), old.record, live());
    await waitFor(() => expect(old.h.only().state).toBe("sent"));
    expect(old.h.only()).toMatchObject({ device: "fixed" });
  });

  it("blocks closing when a previously landed part freed for room goes missing", async () => {
    const { h, source, deps } = await sent();
    expect(await h.queue.freeOldest(deps)).toBe(true);
    const row = { ...statusRow(source, "landed"), on_host: false };
    const mayClose = async (kept: boolean) => {
      await h.queue.reconcile([{ ...row, kept }], h.queue.entries());
      return videoAllowsClose(
        videoSendSummary(
          {
            entries: h.queue.entries(),
            checking: false,
            readDisk: true,
          },
          null,
        ),
      );
    };
    expect(await mayClose(false)).toBe(false);
    expect(await mayClose(true)).toBe(true);
    expect(await mayClose(false)).toBe(false);
  });

  it("offers a segment only while the host keeps it", async () => {
    const { h, source, landed } = await sent();
    expect(h.queue.reclaimable()).toEqual([]);
    await landed();
    expect(h.only()).toMatchObject({ landed: true, kept: true });
    expect(h.queue.reclaimable().map((e) => e.key)).toEqual(["0:0"]);
    await h.queue.reconcile(
      [{ ...statusRow(source, "landed"), kept: false }],
      h.queue.entries(),
    );
    expect(h.only()).toMatchObject({ landed: true, kept: false });
    expect(h.queue.reclaimable()).toEqual([]);
    await landed();
    expect(h.queue.reclaimable()).toHaveLength(1);
  });

  it.each([
    ["removed", "removed"],
    ["gone", "removed"],
    ["fixed", "fixed"],
    ["later", "held"],
  ] as const)("reads %s as a %s copy", async (outcome, device) => {
    const { h, record, landed, deps } = await sent();
    await landed();
    const reclaim = vi.spyOn(record, "reclaim").mockResolvedValue(outcome);
    await h.queue.reclaim("0:0", deps);
    expect(reclaim).toHaveBeenCalledTimes(1);
    expect(h.only()).toMatchObject({ device });
    expect(h.queue.reclaimable()).toHaveLength(device === "held" ? 1 : 0);
  });

  it("confirms with a fresh row and stops once the entry changes", async () => {
    const { h, source, record, landed, deps } = await sent();
    await landed();
    let kept = true;
    const seen: boolean[] = [];
    vi.spyOn(record, "reclaim").mockImplementation(async (given) => {
      seen.push(await given.confirm());
      kept = false;
      seen.push(await given.confirm());
      seen.push(given.mayRun());
      h.queue.reset();
      seen.push(given.mayRun());
      return "removed";
    });
    await h.queue.reclaim("0:0", {
      ...deps,
      rows: async () => [{ ...statusRow(source, "landed"), kept }],
    });
    expect(seen).toEqual([true, false, true, false]);
    expect(h.queue.entries()).toEqual([]);
  });

  it("does not start on a segment it would not offer", async () => {
    const { h, record, deps } = await sent();
    const reclaim = vi.spyOn(record, "reclaim");
    await h.queue.reclaim("0:0", deps);
    expect(reclaim).not.toHaveBeenCalled();
  });
});

describe("open-segment progressive upload in videoSendQueue", () => {
  const PART = VIDEO_UPLOAD_PART_BYTES;

  function openableSource(take: number, segment: number) {
    let state: UploadSegmentState = {
      open: true,
      durableBytes: 0,
      durableDurationSec: 0,
    };
    const source: UploadSource = {
      segment: {
        v: 1,
        take,
        segment,
        rung: "1080p30",
        startSec: 0,
        get bytes() {
          return state.open ? state.durableBytes : state.bytes;
        },
        get durationSec() {
          return state.open ? state.durableDurationSec : state.durationSec;
        },
        get sha256() {
          return state.open ? "" : state.sha256;
        },
      },
      read: async (start, end) => new Uint8Array(end - start),
      durable: true,
      progress: () => state,
    };
    return {
      source,
      setDurable: (durableBytes: number, durableDurationSec: number) => {
        state = { open: true, durableBytes, durableDurationSec };
      },
      seal: (bytes: number, durationSec: number) => {
        state = {
          open: false,
          bytes,
          durationSec,
          sha256: "c".repeat(64),
        };
      },
    };
  }

  it("uploads 16 MiB parts while open, waits without spinning, and transitions seamlessly on seal", async () => {
    const src = openableSource(0, 0);
    let stored = 0;
    const stepLog: string[] = [];
    const h = setup(() => () => {
      const current = src.source.progress!();
      if (current.open) {
        const uploadable = Math.floor(current.durableBytes / PART) * PART;
        if (stored < uploadable) {
          stored += PART;
          h.setStored(stored);
          stepLog.push(`open-part:${String(stored / PART)}`);
          return "more";
        }
        stepLog.push("open-wait");
        return "wait";
      }
      if (stored < current.bytes) {
        stored = current.bytes;
        h.setStored(stored);
        stepLog.push("sealed-tail");
        return "more";
      }
      stepLog.push("sealed-done");
      return "done";
    });
    const recordEvents: string[] = [];
    const record = fakeRecord(recordEvents);
    const sig = live();

    // Opening and pushing < 16 MiB does not instantiate a job.
    h.queue.opened(0, 0, true, {
      source: src.source,
      record: null,
      signal: sig,
      inFlightReads: null,
    });
    src.setDurable(PART - 1, 8);
    h.queue.durable(0, 0, PART - 1, 8);
    expect(h.sources).toHaveLength(0);
    expect(h.only().state).toBe("open");

    // Crossing 16 MiB starts the single job, uploads part 1, then parks in wait.
    src.setDurable(PART + 512, 12);
    h.queue.durable(0, 0, PART + 512, 12);
    await waitFor(() => expect(stepLog).toEqual(["open-part:1", "open-wait"]));
    expect(h.sources).toHaveLength(1);
    expect(h.only()).toMatchObject({
      state: "open",
      durableBytes: PART + 512,
      storedBytes: PART,
    });

    // Growing without crossing 32 MiB does not spin or wake the parked job.
    src.setDurable(PART + 4096, 14);
    h.queue.durable(0, 0, PART + 4096, 14);
    await Promise.resolve();
    expect(stepLog).toEqual(["open-part:1", "open-wait"]);

    // Crossing 32 MiB wakes the SAME job and uploads part 2.
    src.setDurable(2 * PART + 100, 24);
    h.queue.durable(0, 0, 2 * PART + 100, 24);
    await waitFor(() =>
      expect(stepLog).toEqual([
        "open-part:1",
        "open-wait",
        "open-part:2",
        "open-wait",
      ]),
    );
    expect(h.sources).toHaveLength(1);
    expect(h.only()).toMatchObject({ state: "open", storedBytes: 2 * PART });

    // Sealing reuses the existing job, starts queued with 32 MiB already stored,
    // uploads tail + completes, and writes record.sent().
    src.seal(2 * PART + 100, 25);
    h.queue.add(src.source, record, sig);
    expect(h.only()).toMatchObject({
      state: "queued",
      bytes: 2 * PART + 100,
      storedBytes: 2 * PART,
    });
    expect(h.sources).toHaveLength(1);

    await waitFor(() => expect(h.only().state).toBe("sent"));
    expect(stepLog).toEqual([
      "open-part:1",
      "open-wait",
      "open-part:2",
      "open-wait",
      "sealed-tail",
      "sealed-done",
    ]);
    expect(recordEvents).toEqual(["sent"]);
  });

  it("preserves held state across open-to-sealed transition so retry finishes cleanly", async () => {
    const src = openableSource(0, 0);
    let heldOnce = false;
    const h = setup(() => () => {
      if (!heldOnce) {
        heldOnce = true;
        throw hold("no_bucket");
      }
      return "done";
    });
    const events: string[] = [];
    const record = fakeRecord(events);
    const sig = live();

    h.queue.opened(0, 0, true, {
      source: src.source,
      record: null,
      signal: sig,
      inFlightReads: null,
    });
    src.setDurable(PART, 10);
    h.queue.durable(0, 0, PART, 10);
    await waitFor(() => expect(h.time.waiting()).toBe(1));
    expect(h.only()).toMatchObject({ state: "open", reason: "no_bucket" });

    src.seal(PART + 16, 11);
    h.queue.add(src.source, record, sig);
    expect(h.only()).toMatchObject({
      state: "held",
      reason: "no_bucket",
      bytes: PART + 16,
    });
    expect(h.sources).toHaveLength(1);

    h.queue.retry();
    await waitFor(() => expect(h.only().state).toBe("sent"));
    expect(events).toEqual(["sent"]);
  });
});
