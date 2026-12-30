import { expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { roomWord } from "../../test/roomWord";
import { sha256Hex } from "./fingerprint";
import { KEEPER_SAMPLE_RATE, toKeeperPcm } from "./pcm";
import { KeeperSession } from "./session";
import {
  createOpfsSink,
  keeperMetaPath,
  keeperWavPath,
  parseKeeperMeta,
} from "./store";

function withoutCreateWritable(): () => void {
  const proto = FileSystemFileHandle.prototype as unknown as Record<
    string,
    unknown
  >;
  const method = Object.getOwnPropertyDescriptor(proto, "createWritable");
  const stream = Object.getOwnPropertyDescriptor(
    globalThis,
    "FileSystemWritableFileStream",
  );
  delete proto.createWritable;
  Reflect.deleteProperty(globalThis, "FileSystemWritableFileStream");
  expect(typeof proto.createWritable).toBe("undefined");
  expect(
    typeof (globalThis as Record<string, unknown>).FileSystemWritableFileStream,
  ).toBe("undefined");
  return () => {
    if (method) Object.defineProperty(proto, "createWritable", method);
    if (stream)
      Object.defineProperty(globalThis, "FileSystemWritableFileStream", stream);
  };
}

it.each(["default", "writable fallback", "safari-like"] as const)(
  "rolls real OPFS keepers at exact samples with the %s writer",
  async (mode) => {
    const restore = mode === "safari-like" ? withoutCreateWritable() : null;
    try {
      await rollKeepers(mode);
    } finally {
      restore?.();
    }
  },
);

it("truncates at a late pause and finalizes meta with createWritable removed", async () => {
  const restore = withoutCreateWritable();
  const sink = await createOpfsSink();
  const ids = {
    sessionId: `pause-host-${crypto.randomUUID()}`,
    participantId: "p_host",
  };
  const gate = {
    ...ids,
    role: "host" as const,
    consented: true,
    roomState: "recording" as const,
    takeIndex: 0,
    recordingMs: 0,
    muted: false,
    streamAvailable: true,
  };
  const session = new KeeperSession(sink);
  const path = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
  try {
    session.hear(roomWord(ids.sessionId, 0), 0);
    await session.apply(gate);
    session.push(
      Float32Array.from({ length: 19_200 }, (_, i) => Math.sin(i / 20) / 2),
      KEEPER_SAMPLE_RATE,
      0,
    );
    await session.flush();
    expect(session.isWriting).toBe(true);
    const pause = roomWord(ids.sessionId, 5_000, { pauses: [[150, null]] });
    session.hear(pause, 5_000);
    await session.apply({ ...gate, roomState: "paused", recordingMs: 150 });
    expect(session.error).toBeNull();
    await vi.waitFor(() => expect(session.files).toHaveLength(1));
    const kept = Math.round((150 * KEEPER_SAMPLE_RATE) / 1000);
    const wav = await sink.read(path);
    const meta = parseKeeperMeta(await sink.read(keeperMetaPath(path)));
    if (!wav || !meta) throw new Error("missing sealed keeper");
    expect(wav.byteLength).toBe(44 + kept * 2);
    expect(parseWavHeader(wav.slice().buffer).dataSize).toBe(kept * 2);
    expect(meta.complete).toBe(true);
    expect(meta.samplesWritten).toBe(kept);
    expect(meta.fileSha256).toBe(await sha256Hex(wav));
    const names: string[] = [];
    for await (const entry of sink.entries?.(
      path.slice(0, path.lastIndexOf("/")),
    ) ?? []) {
      names.push(entry.name);
    }
    expect(names.filter((name) => name.endsWith(".sharecut-next"))).toEqual([]);
  } finally {
    restore();
    await session.dispose();
    await sink.remove(path);
    await sink.remove(keeperMetaPath(path));
  }
});

async function rollKeepers(
  mode: "default" | "writable fallback" | "safari-like",
) {
  {
    const sink = await createOpfsSink(
      mode === "writable fallback" ? { syncWriter: null } : {},
    );
    const ids = {
      sessionId: `rolling-host-${crypto.randomUUID()}`,
      participantId: "p_host",
    };
    const gate = {
      ...ids,
      role: "host" as const,
      consented: true,
      roomState: "recording" as const,
      takeIndex: 0,
      recordingMs: 23,
      muted: false,
      streamAvailable: true,
    };
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    try {
      await session.apply(gate);
      const a = Float32Array.from({ length: 128 }, (_, i) => (i - 64) / 256);
      const b = Float32Array.from({ length: 128 }, (_, i) => (i - 32) / 256);
      session.push(a, KEEPER_SAMPLE_RATE);
      await session.flush();
      await vi.waitFor(() => expect(session.files).toHaveLength(1));
      expect(session.isWriting).toBe(true);
      session.push(b, KEEPER_SAMPLE_RATE);
      await session.apply({ ...gate, roomState: "stopped" });
      expect(session.error).toBeNull();
      expect(
        session.files.map((m) => [
          m.segmentIndex,
          m.joinOffsetMs,
          m.samplesWritten,
        ]),
      ).toEqual([
        [0, 23, 96],
        [1, 25, 96],
        [2, 27, 64],
      ]);
      const pcm: number[] = [];
      for (const file of session.files) {
        const path = keeperWavPath({
          ...ids,
          takeIndex: 0,
          segmentIndex: file.segmentIndex,
        });
        const wav = await sink.read(path);
        const meta = parseKeeperMeta(await sink.read(keeperMetaPath(path)));
        expect(meta?.complete).toBe(true);
        if (!wav || !meta) throw new Error("missing sealed keeper");
        expect(meta.fileSha256).toBe(await sha256Hex(wav));
        expect(meta.byteLength).toBe(wav.byteLength);
        const header = parseWavHeader(wav.slice().buffer);
        expect(header.dataSize / 2).toBe(meta.samplesWritten);
        const view = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
        for (let i = 0; i < meta.samplesWritten; i++)
          pcm.push(view.getInt16(header.dataOffset + 2 * i, true));
      }
      expect(pcm).toEqual([
        ...toKeeperPcm(a, KEEPER_SAMPLE_RATE),
        ...toKeeperPcm(b, KEEPER_SAMPLE_RATE),
      ]);
    } finally {
      await session.dispose();
      for (let i = 0; i < session.segmentsOpened(0); i++) {
        const path = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: i });
        await sink.remove(path);
        await sink.remove(keeperMetaPath(path));
      }
    }
  }
}
