import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import { keeperMetaBytes } from "../../test/keepers";
import { ApiError } from "../../utils/apiError";
import { keeperMetaPath, keeperWavPath, MemorySink } from "../keeper/store";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "./chunker";
import { memoryUploadTransport, type RecordUploadTransport } from "./transport";
import { useRecordUpload } from "./useRecordUpload";

const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };

const offline = () => new ApiError("Couldn't reach", "network_error");
const refused = () =>
  new ApiError("Not allowed", "record_consent_required", 403);

function never(signal?: AbortSignal): Promise<never> {
  return new Promise((_, reject) => {
    signal?.addEventListener("abort", () => reject(signal.reason));
  });
}

async function heldSink(pcmBytes = 8) {
  const sink = new MemorySink();
  const path = keeperWavPath({ ...ids, segmentIndex: 0 });
  const wav = new Uint8Array(44 + pcmBytes);
  wav.set(pcmWavHeader(pcmBytes));
  await sink.write(path, wav);
  await sink.write(
    keeperMetaPath(path),
    keeperMetaBytes({ ...ids, segmentIndex: 0 }),
  );
  return sink;
}

async function start(transport: RecordUploadTransport, sink?: MemorySink) {
  const held = sink ?? (await heldSink());
  const view = renderHook(
    (roomState: string) =>
      useRecordUpload({
        enabled: true,
        roomState,
        captureSettled: false,
        ...ids,
        transport,
        sink: held,
      }),
    { initialProps: "recording" },
  );
  await act(() => vi.advanceTimersByTimeAsync(0));
  return view;
}

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: false }));
afterEach(() => vi.useRealTimers());

describe("useRecordUpload outage", () => {
  it.each([
    ["offline", offline()],
    ["an abort", new DOMException("Aborted", "AbortError")],
    ["a timeout", new DOMException("late", "TimeoutError")],
    ["a 502", new ApiError("bad gateway", null, 502)],
    ["a 503", new ApiError("unavailable", null, 503)],
    ["a 504", new ApiError("gateway timeout", null, 504)],
  ])("holds %s back for 30 s, then raises it", async (_name, cause) => {
    const transport = memoryUploadTransport();
    transport.status = async () => {
      throw cause;
    };
    const { result, unmount } = await start(transport);
    expect(result.current.retrying).toBe(true);
    expect(result.current.error).toBeNull();
    expect(result.current.outage?.audio?.transient).toBe(true);
    await wait(29_000);
    expect(result.current.error).toBeNull();
    await wait(2_000);
    expect(result.current.retrying).toBe(false);
    expect(result.current.error).not.toBeNull();
    unmount();
  });

  it.each([
    ["a 403", refused()],
    ["a 500", new ApiError("broken", null, 500)],
    ["a storage error", new DOMException("gone", "NotReadableError")],
  ])("raises %s at once", async (_name, cause) => {
    const transport = memoryUploadTransport();
    transport.status = async () => {
      throw cause;
    };
    const { result, unmount } = await start(transport);
    expect(result.current.retrying).toBe(false);
    expect(result.current.error).not.toBeNull();
    unmount();
  });

  it("keeps a refusal raised through a later network blip", async () => {
    const transport = memoryUploadTransport();
    const status = vi.fn().mockRejectedValue(offline());
    status.mockRejectedValueOnce(refused());
    transport.status = status;
    const { result, unmount } = await start(transport);
    await wait(4_000);
    expect(result.current.error).not.toBeNull();
    unmount();
  });

  it("clears on the first pass that succeeds, and counts the next outage afresh", async () => {
    const transport = memoryUploadTransport();
    const good: RecordUploadTransport["status"] = async () => ({
      segments: [
        {
          take_index: 0,
          participant_id: "p_a",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          expected_parts: 1,
          landed: false,
          land_failed: false,
        },
      ],
    });
    transport.status = async () => {
      throw offline();
    };
    const { result, unmount } = await start(transport);
    await wait(40_000);
    expect(result.current.error).not.toBeNull();
    transport.status = good;
    await wait(2_000);
    expect(result.current.error).toBeNull();
    expect(result.current.outage?.audio).toBeUndefined();
    expect(result.current.retrying).toBe(false);
    transport.status = async () => {
      throw offline();
    };
    await wait(20_000);
    expect(result.current.retrying).toBe(true);
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("keeps the 30 s running across a pause", async () => {
    const transport = memoryUploadTransport();
    transport.status = async () => {
      throw offline();
    };
    const { result, rerender, unmount } = await start(transport);
    await wait(20_000);
    rerender("paused");
    await wait(11_000);
    expect(result.current.error).not.toBeNull();
    unmount();
  });

  it("counts a request that never settles as a failed pass", async () => {
    const transport = memoryUploadTransport();
    transport.status = never;
    const { result, unmount } = await start(transport);
    await wait(11_000);
    expect(result.current.retrying).toBe(true);
    expect(result.current.error).toBeNull();
    await wait(21_000);
    expect(result.current.error).not.toBeNull();
    unmount();
  });

  it("does not call a slow part an outage while the host still answers", async () => {
    const transport = memoryUploadTransport();
    const put = vi.fn<RecordUploadTransport["put"]>(({ signal }) =>
      never(signal),
    );
    transport.put = put;
    const sink = await heldSink(RECORD_UPLOAD_PART_PCM_BYTES);
    const { result, unmount } = await start(transport, sink);
    await vi.waitFor(() => expect(put).toHaveBeenCalled());
    await wait(120_000);
    expect(result.current.retrying).toBe(false);
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("notices the host going silent while a part is in flight", async () => {
    const transport = memoryUploadTransport();
    const good = transport.status;
    const put = vi.fn<RecordUploadTransport["put"]>(({ signal }) =>
      never(signal),
    );
    transport.put = put;
    const sink = await heldSink(RECORD_UPLOAD_PART_PCM_BYTES);
    const { result, unmount } = await start(transport, sink);
    await vi.waitFor(() => expect(put).toHaveBeenCalled());
    transport.status = never;
    await wait(20_000);
    expect(result.current.retrying).toBe(true);
    await wait(30_000);
    expect(result.current.error).not.toBeNull();
    transport.status = good;
    await wait(16_000);
    expect(result.current.error).toBeNull();
    expect(result.current.retrying).toBe(false);
    unmount();
  });
});
