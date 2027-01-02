import { renderHook, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import { writeWaiting } from "../keeper/reconcile";
import { keeperWavPath, MemorySink, writeKeeperMeta } from "../keeper/store";
import { inspectKeeperRecovery } from "./recovery";
import { memoryUploadTransport } from "./transport";
import { useRecordUpload } from "./useRecordUpload";

const ids = { sessionId: "s_local", participantId: "p_guest", takeIndex: 0 };
const entry = {
  ...ids,
  segmentIndex: 0,
  sampleRate: 48000,
  joinOffsetMs: 0,
  samplesWritten: 1440,
  complete: false,
} as const;
const path = keeperWavPath(entry);
const bytes = new Uint8Array(44 + 2880);
bytes.set(pcmWavHeader(2880));
bytes.fill(7, 44);

it.each([null, 1000])(
  "keeps pending audio separate from the confirmed upload with clock bound %s",
  async (bound) => {
    const sink = new MemorySink();
    await sink.write(path, bytes);
    await writeWaiting(sink, path, entry, 1000, bound);
    const other = {
      ...entry,
      segmentIndex: 1,
      joinOffsetMs: 40,
      complete: true,
    } as const;
    await sink.write(keeperWavPath(other), bytes);
    await writeKeeperMeta(sink, keeperWavPath(other), other);
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        ...ids,
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        transport,
        sink,
      }),
    );
    try {
      await waitFor(() => expect(result.current.error).toBeTruthy());
      expect(result.current.error).toContain("waiting for room confirmation");
      expect(result.current.error).not.toMatch(/no audio|no readable|will be/i);
      expect(result.current.fileAck).toBe(false);
      expect(transport.joinOffsets).toEqual([40]);
      expect(await sink.read(path)).toEqual(bytes);
    } finally {
      unmount();
    }
  },
);
it("does not report verified local audio for a waiting marker alone", async () => {
  const sink = new MemorySink();
  await writeWaiting(sink, path, entry, 1000, null);
  expect(await inspectKeeperRecovery(sink, path)).toMatchObject({
    kind: "unrecoverable",
    reason: expect.stringContaining("couldn't be verified on this device"),
  });
});
