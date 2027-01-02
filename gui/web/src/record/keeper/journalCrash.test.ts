import { Blob as NodeBlob } from "node:buffer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import { deferred } from "../../test/deferred";
import {
  createFakeSyncOpfs,
  FAKE_KEEPER_DIR,
  type FakeFault,
  type FakeSyncOpfs,
  loopbackSyncWriter,
  patternBytes,
  testJournal,
} from "../../test/fakeSyncOpfs";
import {
  inspectKeeperRecovery,
  recoverKeeperSegment,
} from "../upload/recovery";
import { sha256Hex } from "./fingerprint";
import { decodeJournal, keeperDigest } from "./journal";
import { KEEPER_CHANNELS, KEEPER_FRAME_BYTES, KEEPER_SAMPLE_RATE } from "./pcm";
import {
  type ByteSink,
  createOpfsSink,
  keeperMetaPath,
  roomToneWavPath,
} from "./store";
import type { SyncWriterClient } from "./syncWriterClient";
import {
  createSyncWriterHandler,
  type SyncAccessHandleLike,
  type SyncWriterEngine,
} from "./syncWriterProtocol";

const TARGET = `${FAKE_KEEPER_DIR}/0.json`;
const JOURNAL = `${TARGET}.sharecut-next`;
const OLD = patternBytes(40, 3);
const NEW = patternBytes(10, 91);
const NEW2 = patternBytes(12, 17);
const PRIOR = patternBytes(24, 55);

beforeEach(() => vi.stubGlobal("Blob", NodeBlob));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function sinkOn(fs: FakeSyncOpfs): Promise<ByteSink> {
  fs.install();
  return createOpfsSink({
    syncWriter: loopbackSyncWriter(fs) as unknown as SyncWriterClient,
    verifyWritable: false,
  });
}

const list = (bytes: Uint8Array | null) => (bytes ? Array.from(bytes) : null);

async function attempt(sink: ByteSink, path: string, bytes: Uint8Array) {
  try {
    await sink.write(path, bytes);
    return null;
  } catch (error) {
    return error;
  }
}

type Step = { fault?: FakeFault; bytes: Uint8Array };
type Row = {
  name: string;
  setup: (fs: FakeSyncOpfs) => void;
  steps: Step[];
  expected: Uint8Array;
};

const seedOld = (fs: FakeSyncOpfs) => fs.seed(TARGET, OLD);

const ROWS: Row[] = [
  {
    name: "before step 0",
    setup: seedOld,
    steps: [{ fault: { path: ".sharecut-next", op: "open" }, bytes: NEW }],
    expected: OLD,
  },
  {
    name: "step 0 roll-forward mid-write with a prior valid journal and a torn target",
    setup: (fs) => {
      fs.seed(TARGET, PRIOR.slice(0, 11));
      fs.seed(JOURNAL, testJournal(PRIOR));
    },
    steps: [{ fault: { path: "0.json", op: "write", tear: true }, bytes: NEW }],
    expected: PRIOR,
  },
  {
    name: "step 1 after truncate(0)",
    setup: seedOld,
    steps: [{ fault: { path: ".sharecut-next", op: "write" }, bytes: NEW }],
    expected: OLD,
  },
  {
    name: "step 1 header written and payload partial",
    setup: seedOld,
    steps: [
      {
        fault: { path: ".sharecut-next", op: "write", tear: true },
        bytes: NEW,
      },
    ],
    expected: OLD,
  },
  {
    name: "step 1 full write without flush",
    setup: seedOld,
    steps: [{ fault: { path: ".sharecut-next", op: "flush" }, bytes: NEW }],
    expected: OLD,
  },
  {
    name: "step 1 after flush and close",
    setup: seedOld,
    steps: [{ fault: { path: "0.json", op: "open" }, bytes: NEW }],
    expected: NEW,
  },
  {
    name: "step 2 payload partial",
    setup: seedOld,
    steps: [{ fault: { path: "0.json", op: "write", tear: true }, bytes: NEW }],
    expected: NEW,
  },
  {
    name: "step 2 before truncate with a longer old tail",
    setup: seedOld,
    steps: [{ fault: { path: "0.json", op: "truncate" }, bytes: NEW }],
    expected: NEW,
  },
  {
    name: "step 2 after truncate before flush",
    setup: seedOld,
    steps: [{ fault: { path: "0.json", op: "flush" }, bytes: NEW }],
    expected: NEW,
  },
  {
    name: "step 2 after close",
    setup: seedOld,
    steps: [
      { fault: { path: ".sharecut-next", op: "removeEntry" }, bytes: NEW },
    ],
    expected: NEW,
  },
  {
    name: "step 3 after removeEntry of the journal",
    setup: seedOld,
    steps: [{ bytes: NEW }],
    expected: NEW,
  },
  {
    name: "double fault: a timed out step 2 then a crash inside the next step 1",
    setup: seedOld,
    steps: [
      {
        fault: { path: "0.json", op: "write", tear: true, survive: true },
        bytes: NEW,
      },
      {
        fault: { path: ".sharecut-next", op: "truncate" },
        bytes: NEW2,
      },
    ],
    expected: NEW,
  },
];

describe("journaled whole-file write", () => {
  it.each(ROWS)("reads old or new, never torn: $name", async (row) => {
    const fs = createFakeSyncOpfs();
    row.setup(fs);
    const sink = await sinkOn(fs);
    for (const step of row.steps) {
      const injected = step.fault ? fs.inject(step.fault) : null;
      await attempt(sink, TARGET, step.bytes);
      if (injected) {
        expect(injected.fired).toBe(true);
      }
    }
    fs.restart();
    expect(list(await sink.read(TARGET))).toEqual(Array.from(row.expected));
    await sink.write(TARGET, NEW2);
    expect(list(await sink.read(TARGET))).toEqual(Array.from(NEW2));
    expect(fs.exists(JOURNAL)).toBe(false);
  });

  it("a plain write lands the new bytes and leaves no journal", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    const sink = await sinkOn(fs);
    await sink.write(TARGET, NEW);
    expect(list(fs.bytes(TARGET))).toEqual(Array.from(NEW));
    expect(fs.exists(JOURNAL)).toBe(false);
  });

  it("a crash after the journal is removed from remove() leaves the target", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    fs.seed(JOURNAL, testJournal(NEW));
    const sink = await sinkOn(fs);
    const injected = fs.inject({ path: "0.json", op: "removeEntry" });
    await expect(sink.remove(TARGET)).rejects.toThrow("fake crash");
    expect(injected.fired).toBe(true);
    fs.restart();
    expect(fs.exists(JOURNAL)).toBe(false);
    expect(list(await sink.read(TARGET))).toEqual(Array.from(OLD));
  });

  it("remove deletes the journal before the target", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    fs.seed(JOURNAL, testJournal(NEW));
    const sink = await sinkOn(fs);
    await sink.remove(TARGET);
    const removals = fs.log.filter((entry) => entry.startsWith("removeEntry"));
    expect(removals).toEqual([
      `removeEntry ${JOURNAL}`,
      `removeEntry ${TARGET}`,
    ]);
    expect(fs.exists(TARGET)).toBe(false);
  });

  it("remove rejects when the journal cannot be removed and keeps the target", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    fs.seed(JOURNAL, testJournal(NEW));
    const release = fs.hold(JOURNAL);
    const sink = await sinkOn(fs);
    await expect(sink.remove(TARGET)).rejects.toMatchObject({
      name: "NoModificationAllowedError",
    });
    release();
    expect(fs.exists(TARGET)).toBe(true);
  });

  it("the fallback write commits the swap and then removes the journal", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    seedOld(fs);
    fs.seed(JOURNAL, testJournal(NEW));
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: null,
      verifyWritable: false,
    });
    await sink.write(TARGET, NEW2);
    expect(list(fs.bytes(TARGET))).toEqual(Array.from(NEW2));
    expect(fs.exists(JOURNAL)).toBe(false);
    expect(fs.log.indexOf(`writable.close ${TARGET}`)).toBeLessThan(
      fs.log.indexOf(`removeEntry ${JOURNAL}`),
    );
  });
});

describe("journal visibility", () => {
  it("entries hides the journal sidecar so directory offsets stay stable", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(`${FAKE_KEEPER_DIR}/0.wav`, OLD);
    fs.seed(TARGET, OLD);
    const sink = await sinkOn(fs);
    const names = async () => {
      const out: string[] = [];
      for await (const entry of sink.entries?.(FAKE_KEEPER_DIR) ?? []) {
        out.push(entry.name);
      }
      return out;
    };
    const before = await names();
    fs.seed(JOURNAL, testJournal(NEW));
    expect(await names()).toEqual(before);
    expect([...before].sort()).toEqual(["0.json", "0.wav"]);
  });

  it("nextSegmentIndex ignores a journal sidecar", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(`${FAKE_KEEPER_DIR}/0.wav`, OLD);
    fs.seed(`${FAKE_KEEPER_DIR}/1.json.sharecut-next`, testJournal(NEW));
    const sink = await sinkOn(fs);
    expect(await sink.nextSegmentIndex("a", 0, "p")).toBe(1);
  });
});

describe("seqlock reads", () => {
  it("returns the journal payload when a valid journal exists over a torn target", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(TARGET, NEW.slice(0, 3));
    fs.seed(JOURNAL, testJournal(NEW));
    const sink = await sinkOn(fs);
    expect(list(await sink.read(TARGET))).toEqual(Array.from(NEW));
    const blob = await sink.readBlob?.(TARGET);
    expect(list(new Uint8Array((await blob?.arrayBuffer()) ?? []))).toEqual(
      Array.from(NEW),
    );
    expect(await sink.modifiedAt?.(TARGET)).toEqual(expect.any(Number));
  });

  it("retries when a journal appears between the journal check and the target read", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    const sink = await sinkOn(fs);
    vi.useFakeTimers();
    fs.inject({
      path: "0.json",
      op: "getFile",
      run: () => fs.seed(JOURNAL, testJournal(NEW)),
    });
    const read = sink.read(TARGET);
    await vi.advanceTimersByTimeAsync(500);
    expect(list(await read)).toEqual(Array.from(NEW));
  });

  it("ignores a stale invalid journal without looping", async () => {
    const fs = createFakeSyncOpfs();
    seedOld(fs);
    fs.seed(JOURNAL, patternBytes(20, 1));
    const sink = await sinkOn(fs);
    expect(list(await sink.read(TARGET))).toEqual(Array.from(OLD));
    expect(fs.countOf(`getFile ${TARGET}`)).toBe(1);
  });

  it.each([
    [
      "one flipped payload byte",
      (bytes: Uint8Array) => bytes.set([(bytes.at(51) ?? 0) ^ 0x01], 51),
    ],
    ["a zero-filled payload", (bytes: Uint8Array) => bytes.fill(0, 48)],
  ])(
    "ignores a journal of the right length with %s and reads the target",
    async (_name, corrupt) => {
      const torn = testJournal(NEW);
      corrupt(torn);
      expect(await decodeJournal(testJournal(NEW), keeperDigest)).toEqual(NEW);
      expect(await decodeJournal(torn, keeperDigest)).toBeNull();
      const fs = createFakeSyncOpfs();
      seedOld(fs);
      fs.seed(JOURNAL, torn);
      const sink = await sinkOn(fs);
      expect(list(await sink.read(TARGET))).toEqual(Array.from(OLD));
      await sink.write(TARGET, NEW2);
      expect(list(await sink.read(TARGET))).toEqual(Array.from(NEW2));
      expect(fs.exists(JOURNAL)).toBe(false);
    },
  );

  it("reads the intact target while the journal is busy", async () => {
    const fs = createFakeSyncOpfs({ lockedRead: "throws" });
    seedOld(fs);
    fs.seed(JOURNAL, testJournal(NEW));
    const release = fs.hold(JOURNAL);
    const sink = await sinkOn(fs);
    expect(list(await sink.read(TARGET))).toEqual(Array.from(OLD));
    release();
  });

  it("reads the journal's payload, never the torn target, while a roll-forward rewrites it", async () => {
    const fs = createFakeSyncOpfs({ lockedRead: "throws" });
    fs.seed(TARGET, NEW.slice(0, 3));
    fs.seed(JOURNAL, testJournal(NEW));
    const base = fs.engine();
    const entered = deferred();
    const gate = deferred();
    let gated = false;
    const engine: SyncWriterEngine = {
      ...base,
      async openHandle(path, options) {
        if (path === TARGET && !gated) {
          gated = true;
          entered.resolve();
          await gate.promise;
        }
        return base.openHandle(path, options);
      },
    };
    const handler = createSyncWriterHandler(engine);
    const writer = {
      async writeFile(path: string, bytes: Uint8Array) {
        const reply = await handler({
          type: "writeFile",
          id: 1,
          path,
          bytes: bytes.slice().buffer as ArrayBuffer,
        });
        if (reply.type === "error") {
          throw Object.assign(new Error(reply.message), { name: reply.name });
        }
      },
    } as unknown as SyncWriterClient;
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: writer,
      verifyWritable: false,
    });
    const writing = sink.write(TARGET, NEW2);
    await entered.promise;
    expect(list(await sink.read(TARGET))).toEqual(Array.from(NEW));
    gate.resolve();
    await writing;
    expect(list(await sink.read(TARGET))).toEqual(Array.from(NEW2));
  });

  it("retries a lock error on the target and then reads it", async () => {
    const fs = createFakeSyncOpfs({ lockedRead: "throws" });
    seedOld(fs);
    const release = fs.hold(TARGET);
    const sink = await sinkOn(fs);
    vi.useFakeTimers();
    const read = sink.read(TARGET);
    await vi.advanceTimersByTimeAsync(0);
    release();
    await vi.advanceTimersByTimeAsync(500);
    expect(list(await read)).toEqual(Array.from(OLD));
  });

  it("rethrows the lock error name once the retries are exhausted", async () => {
    const fs = createFakeSyncOpfs({ lockedRead: "throws" });
    seedOld(fs);
    fs.hold(TARGET);
    const sink = await sinkOn(fs);
    vi.useFakeTimers();
    const read = sink.read(TARGET);
    const assertion = expect(read).rejects.toMatchObject({
      name: "NoModificationAllowedError",
    });
    await vi.advanceTimersByTimeAsync(2_000);
    await assertion;
  });
});

describe("room tone journaling", () => {
  it("a journaled 5.8 MB write interrupted at step 2 still reads the intended WAV", async () => {
    const fs = createFakeSyncOpfs();
    const path = roomToneWavPath("room1", "p_a");
    const tone = patternBytes(5_800_000, 9);
    const sink = await sinkOn(fs);
    const injected = fs.inject({ path: ".wav", op: "write", tear: true });
    await attempt(sink, path, tone);
    expect(injected.fired).toBe(true);
    fs.restart();
    const blob = await sink.readBlob?.(path);
    expect(blob?.size).toBe(tone.byteLength);
    const read = await sink.read(path);
    expect(read ? await sha256Hex(read) : null).toBe(await sha256Hex(tone));
    const viaBlob = new Uint8Array((await blob?.arrayBuffer()) ?? []);
    expect(await sha256Hex(viaBlob)).toBe(await sha256Hex(tone));
  });
});

describe("rewriteHeader crash points", () => {
  const WAV = `${FAKE_KEEPER_DIR}/0.wav`;
  const FULL_FRAMES = 200;
  const KEPT_FRAMES = 80;
  const headerFor = (frames: number) =>
    pcmWavHeader(
      frames * KEEPER_FRAME_BYTES,
      KEEPER_SAMPLE_RATE,
      KEEPER_CHANNELS,
    );
  const fullWav = () => {
    const out = new Uint8Array(44 + FULL_FRAMES * KEEPER_FRAME_BYTES);
    out.set(headerFor(FULL_FRAMES), 0);
    out.set(patternBytes(FULL_FRAMES * KEEPER_FRAME_BYTES, 5), 44);
    return out;
  };
  const keptLength = 44 + KEPT_FRAMES * KEEPER_FRAME_BYTES;

  async function seedPending(fs: FakeSyncOpfs, sink: ByteSink) {
    fs.seed(WAV, fullWav());
    await sink.write(
      keeperMetaPath(WAV),
      new TextEncoder().encode(
        JSON.stringify({
          sessionId: "a",
          takeIndex: 0,
          participantId: "p",
          segmentIndex: 0,
          sampleRate: KEEPER_SAMPLE_RATE,
          joinOffsetMs: 0,
          samplesWritten: 0,
          complete: false,
        }),
      ),
    );
  }

  async function recoveredPcmBytes(sink: ByteSink) {
    const status = await inspectKeeperRecovery(sink, WAV);
    if (status.kind !== "recoverable") {
      throw new Error(`not recoverable: ${status.kind}`);
    }
    await recoverKeeperSegment(sink, WAV, status.plan);
    return status.plan.pcmBytes;
  }

  it("truncates then writes the header in place and keeps the PCM prefix", async () => {
    const fs = createFakeSyncOpfs();
    const sink = await sinkOn(fs);
    await seedPending(fs, sink);
    await sink.rewriteHeader?.(WAV, headerFor(KEPT_FRAMES), keptLength);
    const out = fs.bytes(WAV);
    expect(out?.byteLength).toBe(keptLength);
    expect(list(out?.subarray(0, 44) ?? null)).toEqual(
      Array.from(headerFor(KEPT_FRAMES)),
    );
    expect(list(out?.subarray(44) ?? null)).toEqual(
      Array.from(fullWav().subarray(44, keptLength)),
    );
    expect(fs.log.filter((e) => e === `truncate ${WAV}`)).toHaveLength(1);
  });

  it.each([
    ["after the truncate flush", { path: "0.wav", op: "write" }, KEPT_FRAMES],
    [
      "after the header write before its flush",
      { path: "0.wav", op: "flush", nth: 2 },
      KEPT_FRAMES,
    ],
    [
      "after the header flush before close",
      { path: "0.wav", op: "close" },
      KEPT_FRAMES,
    ],
  ])(
    "recovery brings back exactly the kept audio %s",
    async (_name, fault, frames) => {
      const fs = createFakeSyncOpfs();
      const sink = await sinkOn(fs);
      await seedPending(fs, sink);
      const injected = fs.inject(fault);
      await expect(
        sink.rewriteHeader?.(WAV, headerFor(KEPT_FRAMES), keptLength),
      ).rejects.toThrow("fake crash");
      expect(injected.fired).toBe(true);
      fs.restart();
      expect(await recoveredPcmBytes(sink)).toBe(frames * KEEPER_FRAME_BYTES);
    },
  );

  it("a crash after the truncate but before its flush recovers the full or the kept audio, never more", async () => {
    const fs = createFakeSyncOpfs();
    const sink = await sinkOn(fs);
    await seedPending(fs, sink);
    const injected = fs.inject({ path: "0.wav", op: "flush", nth: 1 });
    await expect(
      sink.rewriteHeader?.(WAV, headerFor(KEPT_FRAMES), keptLength),
    ).rejects.toThrow("fake crash");
    expect(injected.fired).toBe(true);
    fs.restart();
    const pcm = await recoveredPcmBytes(sink);
    expect([KEPT_FRAMES, FULL_FRAMES]).toContain(pcm / KEEPER_FRAME_BYTES);
  });

  it("rejects a missing file instead of creating it", async () => {
    const fs = createFakeSyncOpfs();
    const sink = await sinkOn(fs);
    await expect(
      sink.rewriteHeader?.(WAV, headerFor(KEPT_FRAMES), keptLength),
    ).rejects.toMatchObject({ name: "NotFoundError" });
    expect(fs.exists(WAV)).toBe(false);
  });

  it("rejects a file shorter than the kept length", async () => {
    const fs = createFakeSyncOpfs();
    const sink = await sinkOn(fs);
    fs.seed(WAV, fullWav().slice(0, 100));
    await expect(
      sink.rewriteHeader?.(WAV, headerFor(KEPT_FRAMES), keptLength),
    ).rejects.toThrow(
      "The finalized full-quality recording changed before its details were saved.",
    );
    expect(fs.bytes(WAV)?.byteLength).toBe(100);
  });

  it("header-first order would leak audio past the pause cutoff (documentation control)", async () => {
    const fs = createFakeSyncOpfs();
    const sink = await sinkOn(fs);
    await seedPending(fs, sink);
    const engine = fs.engine() as unknown as {
      openHandle(
        path: string,
        opts: { create: boolean },
      ): Promise<SyncAccessHandleLike>;
    };
    const handle = await engine.openHandle(WAV, { create: false });
    await handle.write(headerFor(KEPT_FRAMES), { at: 0 });
    await handle.flush();
    fs.restart();
    expect(await recoveredPcmBytes(sink)).toBe(
      FULL_FRAMES * KEEPER_FRAME_BYTES,
    );
  });
});

it("keeps provisional PCM out of the legacy WAV inventory across a crash and a confirmed rewrite", async () => {
  const fs = createFakeSyncOpfs();
  const sink = await sinkOn(fs);
  const path = FAKE_KEEPER_DIR + "/0.wav";
  const provisional = FAKE_KEEPER_DIR + "/0.pending";
  const stream = await sink.open(path, true);
  await stream.write(pcmWavHeader(0), 0);
  await stream.write(new Uint8Array([1, 0, 2, 0]), 44);
  await stream.close();
  const ids = {
    sessionId: "a",
    participantId: "p",
    takeIndex: 0,
    segmentIndex: 0,
  };
  const sidecar = keeperMetaPath(path);
  await sink.write(
    sidecar,
    new TextEncoder().encode(
      JSON.stringify({
        ...ids,
        sampleRate: 48000,
        joinOffsetMs: 0,
        wallMs: 1000,
        samplesWritten: 2,
        waiting: true,
      }),
    ),
  );
  fs.restart();
  expect(fs.exists(path)).toBe(false);
  expect(fs.bytes(provisional)?.byteLength).toBe(48);
  const reopened = await sinkOn(fs);
  expect(await reopened.nextSegmentIndex("a", 0, "p")).toBe(1);
  const { scanAllOriginKeepers } = await import("../upload/recovery");
  expect((await scanAllOriginKeepers(reopened))[0]?.waiting).toBe(true);
  const { reconcileInventory } = await import("./reconcile");
  await reconcileInventory(reopened, "a", "p", [
    {
      take_index: 0,
      session_start_wall_ms: 1000,
      consented_participant_ids: ["p"],
      stopped_wall_ms: 1001,
      pauses: [],
    },
  ]);
  const again = await sinkOn(fs);
  expect((await scanAllOriginKeepers(again))[0]?.complete).toBe(true);
  expect(fs.exists(path)).toBe(false);
  expect(list((await again.read(path))?.slice(44) ?? null)).toEqual([
    1, 0, 2, 0,
  ]);
  fs.seed(path, patternBytes(50, 4));
  await expect(again.remove(path)).rejects.toThrow("share a file name");
  expect(fs.exists(path)).toBe(true);
  expect(fs.exists(provisional)).toBe(true);
});

it("reserves a non-playable name before the first microphone timestamp arrives", async () => {
  const fs = createFakeSyncOpfs();
  const sink = await sinkOn(fs);
  const { KeeperSession } = await import("./session");
  const { roomWord } = await import("../../test/roomWord");
  const session = new KeeperSession(sink);
  const start = 1700000000000;
  session.hear(roomWord("a", 0), start);
  await session.apply(
    {
      sessionId: "a",
      participantId: "p",
      takeIndex: 0,
      role: "guest",
      consented: true,
      roomState: "recording",
      recordingMs: 0,
      streamAvailable: true,
      muted: false,
    },
    start,
  );
  session.push(new Float32Array(480).fill(0.125), 48000, start);
  await session.dispose();
  expect(session.error).toBeNull();
  expect(fs.exists(FAKE_KEEPER_DIR + "/0.wav")).toBe(false);
  expect(fs.bytes(FAKE_KEEPER_DIR + "/0.pending")?.byteLength).toBe(44 + 960);
  const { scanAllOriginKeepers } = await import("../upload/recovery");
  expect((await scanAllOriginKeepers(await sinkOn(fs)))[0]?.waiting).toBe(true);
});
