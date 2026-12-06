import { expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { sha256Hex } from "./fingerprint";
import { KEEPER_SAMPLE_RATE, toKeeperPcm } from "./pcm";
import { KeeperSession } from "./session";
import {
  createOpfsSink,
  keeperMetaPath,
  keeperWavPath,
  parseKeeperMeta,
} from "./store";

it.each(["default", "writable fallback"] as const)(
  "rolls real OPFS keepers at exact samples with the %s writer",
  async (mode) => {
    const sink = await createOpfsSink(
      mode === "default" ? {} : { syncWriter: null },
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
  },
);
