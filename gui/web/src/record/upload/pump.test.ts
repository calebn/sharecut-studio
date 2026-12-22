import { afterEach, describe, expect, it, vi } from "vitest";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "./chunker";
import { uploadKeeperWav } from "./pump";
import { memoryUploadTransport, type RecordUploadTransport } from "./transport";

function wavWithPcm(bytes: number): Uint8Array {
  const wav = new Uint8Array(44 + bytes);
  wav.fill(7, 44);
  return wav;
}

describe("uploadKeeperWav", () => {
  it("surfaces an explicit recovery path for a zero-sample finalized keeper", async () => {
    await expect(
      uploadKeeperWav({
        wav: new Uint8Array(44),
        takeIndex: 0,
        segmentIndex: 0,
        transport: memoryUploadTransport(),
        ackedParts: [],
        fileAck: false,
      }),
    ).rejects.toThrow("Resume saving, or download your full-quality recording");
  });
  it("resumes after a killed mid-session PUT", async () => {
    const transport = memoryUploadTransport();
    const wav = wavWithPcm(RECORD_UPLOAD_PART_PCM_BYTES + 8);
    transport.failNext = true;
    await expect(
      uploadKeeperWav({
        wav,
        takeIndex: 0,
        segmentIndex: 0,
        transport,
        ackedParts: [],
        fileAck: false,
      }),
    ).rejects.toThrow("killed");
    const status = await transport.status();
    expect(status.segments[0]?.acked_parts ?? []).toEqual([]);
    const done = await uploadKeeperWav({
      wav,
      takeIndex: 0,
      segmentIndex: 0,
      transport,
      ackedParts: [],
      fileAck: false,
    });
    expect(done.fileAck).toBe(true);
    expect(done.total).toBe(2);
    expect(transport.puts).toBe(2);
  });

  it("skips already-acked parts on resume", async () => {
    const transport = memoryUploadTransport();
    const wav = wavWithPcm(RECORD_UPLOAD_PART_PCM_BYTES + 8);
    const again = await uploadKeeperWav({
      wav,
      takeIndex: 0,
      segmentIndex: 0,
      transport,
      ackedParts: [0],
      fileAck: false,
    });
    expect(again.fileAck).toBe(true);
    expect(transport.puts).toBe(1);
  });

  it("does not re-PUT an already file-acked segment", async () => {
    const transport = memoryUploadTransport();
    const wav = wavWithPcm(8);
    const done = await uploadKeeperWav({
      wav,
      takeIndex: 0,
      segmentIndex: 0,
      transport,
      ackedParts: [0],
      fileAck: true,
    });
    expect(done.fileAck).toBe(true);
    expect(transport.puts).toBe(0);
  });

  it("does not treat a file ACK as confirmed landing", async () => {
    const transport = memoryUploadTransport();
    const result = await uploadKeeperWav({
      wav: wavWithPcm(8),
      takeIndex: 0,
      segmentIndex: 0,
      transport,
      ackedParts: [0],
      fileAck: true,
      landed: false,
      landFailed: true,
    });
    expect(result.fileAck).toBe(true);
    expect(result.landed).toBe(false);
    expect(result.landFailed).toBe(true);
  });
});

describe("uploadKeeperWav when a part never answers", () => {
  afterEach(() => vi.useRealTimers());

  it("fails the pass in the end, but not while a slow link could still be sending", async () => {
    vi.useFakeTimers();
    const put = vi.fn<RecordUploadTransport["put"]>(
      ({ signal }) =>
        new Promise((_, reject) => {
          signal?.addEventListener("abort", () => reject(signal.reason));
        }),
    );
    const failed = vi.fn();
    void uploadKeeperWav({
      wav: wavWithPcm(RECORD_UPLOAD_PART_PCM_BYTES),
      takeIndex: 0,
      segmentIndex: 0,
      transport: { ...memoryUploadTransport(), put },
      ackedParts: [],
      fileAck: false,
    }).catch(failed);
    await vi.waitFor(() => expect(put).toHaveBeenCalled());
    await vi.advanceTimersByTimeAsync(6 * 60_000);
    expect(failed).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(4 * 60_000);
    expect(failed).toHaveBeenCalledWith(
      expect.objectContaining({ name: "TimeoutError" }),
    );
  });
});
