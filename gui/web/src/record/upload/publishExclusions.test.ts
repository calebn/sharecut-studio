import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { hostRecordUploadTransport } from "../../api/sharesRecord";
import { PARTICIPANT, SESSION, seedKeeper } from "../../test/inbox/keeperRig";
import { ApiError } from "../../utils/apiError";
import {
  type Exclusion,
  exclusionAt,
  reserveExclusion,
} from "../keeper/exclusion";
import { keeperWavPath, MemorySink } from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import { guestRecordUploadTransport } from "./http";
import {
  type RecordExclusionRequest,
  type RecordUploadTransport,
} from "./transport";
import { type UploadArgs, useRecordUpload } from "./useRecordUpload";
import { useRecoveryUpload } from "./useRecoveryUpload";

const marker: Exclusion = {
  sessionId: SESSION,
  participantId: PARTICIPANT,
  takeIndex: 0,
  segmentIndex: 0,
  joinOffsetMs: 1500,
  excluded: true,
  start_wall_ms: 1510,
  end_wall_ms: 1520,
};
const request: RecordExclusionRequest = {
  session_id: SESSION,
  take_index: 0,
  segment_index: 0,
  start_wall_ms: 1510,
  end_wall_ms: 1520,
};
const path = keeperWavPath(marker);
const inventory = {
  take_index: 0,
  stopped_wall_ms: 1500,
  session_start_wall_ms: 0,
  session_start_iso: "",
  pauses: [],
  consented_participant_ids: [PARTICIPANT],
  segment_reports: { [PARTICIPANT]: 1 },
};
const recovery: RecordRecoveryBootstrap = {
  mode: "record_recovery",
  kind: "record",
  token: "tok",
  role: "recovery",
  session_id: SESSION,
  participant_id: PARTICIPANT,
  participant_name: "Jo",
  capabilities: ["recover"],
  episode: { name: "Room" },
  build: { capture: false, monitor: false, upload: true },
  expires_at: null,
  takes: [
    {
      take_index: 0,
      recording_ms: 1500,
      stopped_wall_ms: 1500,
      owed_segments: 1,
      excluded_segments: [],
    },
  ],
  uploads: { segments: [] },
};
async function fixture() {
  const sink = new MemorySink();
  await reserveExclusion(sink, path, marker);
  const exclude = vi
    .fn<NonNullable<RecordUploadTransport["exclude"]>>()
    .mockResolvedValue({ excluded: true });
  const put = vi.fn();
  const transport = { status: async () => ({ segments: [] }), put, exclude };
  const args: UploadArgs = {
    sessionId: SESSION,
    participantId: PARTICIPANT,
    takeIndex: 0,
    transport,
    sink,
    enabled: true,
    roomState: "stopped",
    captureSettled: true,
    takes: [{ ...inventory, excluded_segments: {} }],
  };
  return { args, sink, transport, exclude, put };
}
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
describe("recording exclusion transport", () => {
  it.each([
    ["host", "/api/record/upload/exclude?path=%2Fp%20a", null, null],
    ["guest", "/api/rec/tok%2F1/upload/exclude", PARTICIPANT, "lease"],
    ["recovery", "/api/rec/tok%2F1/upload/exclude", PARTICIPANT, null],
  ] as const)(
    "posts only identity and timing through the authenticated %s route",
    async (mode, url, participant, lease) => {
      const fetcher = vi.fn(
        async (_input: RequestInfo | URL, _init?: RequestInit) =>
          Response.json({ excluded: true }),
      );
      vi.stubGlobal("fetch", fetcher);
      const transport =
        mode === "host"
          ? hostRecordUploadTransport("/p a")
          : guestRecordUploadTransport(
              "tok/1",
              PARTICIPANT,
              lease ?? undefined,
            );
      await expect(
        transport.exclude?.(request, new AbortController().signal),
      ).resolves.toEqual({ excluded: true });
      const call = fetcher.mock.calls[0]!;
      expect(call[0]).toBe(url);
      const init = call[1]!;
      expect(init.method).toBe("POST");
      const headers = new Headers(init.headers);
      expect(headers.get("X-Record-Participant")).toBe(participant);
      expect(headers.get("X-Record-Lease")).toBe(lease);
      expect(headers.get("Content-Type")).toBe("application/json");
      if (mode !== "host") expect(headers.has("X-Podcast-Token")).toBe(false);
      expect(init.body).toBe(JSON.stringify(request));
    },
  );
  it("defers until Stop has settled, retries a lost reply, and never counts an audio file", async () => {
    vi.useFakeTimers();
    const { args, sink, exclude, put } = await fixture();
    exclude.mockRejectedValueOnce(new TypeError("lost reply"));
    const { rerender, result } = renderHook(
      (props: UploadArgs) => useRecordUpload(props),
      { initialProps: { ...args, captureSettled: false } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(exclude).not.toHaveBeenCalled();
    rerender({ ...args, captureSettled: true });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(exclude).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    expect(exclude.mock.calls.map(([body]) => body)).toEqual([
      request,
      request,
    ]);
    expect(result.current).toMatchObject({
      fileAck: false,
      landed: false,
      segments: [],
      notRecorded: 1,
      error: null,
    });
    expect(put).not.toHaveBeenCalled();
    expect(await exclusionAt(sink, path)).toEqual(marker);
  });
  it("does not send exclusions to a legacy host or turn one into a WAV", async () => {
    const { args, exclude, put } = await fixture();
    const { result } = renderHook(() =>
      useRecordUpload({ ...args, takes: [inventory] }),
    );
    await waitFor(() =>
      expect(result.current.error).toMatch(/outside the recording/),
    );
    expect(exclude).not.toHaveBeenCalled();
    expect(put).not.toHaveBeenCalled();
  });
  it("replays a recovery marker after a lost response without claiming any file was saved", async () => {
    const { sink, transport, exclude, put } = await fixture();
    exclude.mockRejectedValueOnce(new TypeError("lost response"));
    const options = {
      sinkFactory: async () => sink,
      transport,
      offlinePollMs: 10,
    };
    const { result } = renderHook(() =>
      useRecoveryUpload(recovery, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("no-takes"));
    expect(exclude.mock.calls.map(([body]) => body)).toEqual([
      request,
      request,
    ]);
    expect(put).not.toHaveBeenCalled();
    expect(recovery.takes[0]?.excluded_segments).toEqual([]);
  });
  it("retried recovery retains earlier confirmations while retrying the lost one", async () => {
    const { sink, transport, exclude } = await fixture();
    const next = { ...marker, segmentIndex: 1 };
    await reserveExclusion(sink, keeperWavPath(next), next);
    exclude
      .mockResolvedValueOnce({ excluded: true })
      .mockRejectedValueOnce(new TypeError("lost"));
    const options = {
      sinkFactory: async () => sink,
      transport,
      offlinePollMs: 10,
    };
    const { result } = renderHook(() =>
      useRecoveryUpload(recovery, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("no-takes"));
    expect(exclude.mock.calls.map(([body]) => body.segment_index)).toEqual([
      0, 1, 1,
    ]);
  });
  it("rechecks a conflict against the real file instead of declaring a dead link", async () => {
    const { sink, transport, exclude } = await fixture();
    exclude.mockRejectedValueOnce(
      new ApiError("conflict", "record_upload_refused", 400),
    );
    const status = vi
      .fn()
      .mockResolvedValueOnce({ segments: [] })
      .mockResolvedValueOnce({
        segments: [
          {
            participant_id: PARTICIPANT,
            take_index: 0,
            segment_index: 0,
            acked_parts: [0],
            file_ack: true,
          },
        ],
      });
    const options = {
      sinkFactory: async () => sink,
      transport: { ...transport, status },
    };
    const { result } = renderHook(() =>
      useRecoveryUpload(recovery, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("saved"));
    expect(exclude).toHaveBeenCalledOnce();
    expect(status).toHaveBeenCalledTimes(2);
  });
  it("does not mistake a missing confirmation for success", async () => {
    const { sink, transport, exclude } = await fixture();
    exclude.mockResolvedValueOnce({} as never);
    const options = {
      sinkFactory: async () => sink,
      transport,
      offlinePollMs: 60_000,
    };
    const { result } = renderHook(() =>
      useRecoveryUpload(recovery, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("host-offline"));
    expect(await exclusionAt(sink, path)).toEqual(marker);
  });
  it("still sends a real file before asking the host to account for an excluded index", async () => {
    const { sink, transport, exclude, put } = await fixture();
    const { fileSha256 } = await seedKeeper(sink, { segmentIndex: 1 });
    put.mockResolvedValue({ acked: true, file_ack: true, landed: true });
    const connection = {
      ...transport,
      status: async () => ({
        segments: put.mock.calls.length
          ? [
              {
                take_index: 0,
                segment_index: 1,
                participant_id: PARTICIPANT,
                file_ack: true,
                acked_parts: [0],
                file_sha256: fileSha256,
              },
            ]
          : [],
      }),
    };
    const options = { sinkFactory: async () => sink, transport: connection };
    const { result } = renderHook(() =>
      useRecoveryUpload(recovery, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("saved"));
    expect(put).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ segmentIndex: 1 }),
    );
    expect(put).toHaveBeenCalledBefore(exclude);
  });
});

it("does not replace a confirmed recording on a stale exclusion retry", async () => {
  const { sink } = await fixture();
  await reserveExclusion(sink, path, marker);
  await seedKeeper(sink);
  const snapshot = new Map(
    Array.from(sink.files, ([key, bytes]) => [key, bytes.slice()] as const),
  );
  await expect(reserveExclusion(sink, path, marker)).rejects.toThrow(
    "confirmed",
  );
  expect(sink.files).toEqual(snapshot);
});
