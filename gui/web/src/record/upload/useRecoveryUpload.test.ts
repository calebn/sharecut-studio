import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  PARTICIPANT,
  SESSION,
  seedKeeper,
  seedRoomTone,
} from "../../test/inbox/keeperRig";
import { ApiError } from "../../utils/apiError";
import { ROOM_TONE_TAKE_INDEX } from "../inbox/wire";
import { type ByteSink, MemorySink, roomToneWavPath } from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import type { RecordUploadTransport } from "./transport";
import { useRecoveryUpload } from "./useRecoveryUpload";

const bootstrap: RecordRecoveryBootstrap = {
  mode: "record_recovery",
  kind: "record",
  token: "recover-tok",
  role: "recovery",
  session_id: SESSION,
  participant_id: PARTICIPANT,
  participant_name: "Ava",
  capabilities: ["recover"],
  episode: { name: "Shot of Truth" },
  build: { capture: false, monitor: false, upload: true },
  takes: [{ take_index: 0, recording_ms: 65_000, stopped_wall_ms: 1000 }],
  uploads: { session_id: SESSION, segments: [] },
  expires_at: "2026-12-11T00:00:00Z",
};

const hostAway: RecordUploadTransport = {
  status: () => Promise.reject(new TypeError("offline")),
  put: () => Promise.reject(new TypeError("offline")),
};

function mount(sinkFactory: () => Promise<ByteSink>) {
  const options = {
    sinkFactory,
    transport: hostAway,
    offlinePollMs: 600_000,
  };
  return renderHook(() => useRecoveryUpload(bootstrap, "tok", options));
}

const keeper = { takeIndex: 0, segmentIndex: 0 };
const tone = { takeIndex: ROOM_TONE_TAKE_INDEX, segmentIndex: 0 };

describe("useRecoveryUpload local files", () => {
  it("lists complete and unrecoverable segments and room tone", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const { wavPath } = await seedKeeper(sink, {
      segmentIndex: 1,
      complete: false,
    });
    await sink.write(wavPath, new Uint8Array(100));
    await seedRoomTone(sink);
    const { result } = mount(async () => sink);
    await waitFor(() => expect(result.current.phase).toBe("host-offline"));
    expect(result.current.localSegments).toEqual([
      keeper,
      { takeIndex: 0, segmentIndex: 1 },
      tone,
    ]);
    expect(result.current.localSegmentCount).toBe(2);
  });

  it("assumes room tone until a read finds none, or cannot tell", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const none = mount(async () => sink);
    expect(none.result.current.localSegments).toEqual([tone]);
    await waitFor(() =>
      expect(none.result.current.localSegments).toEqual([keeper]),
    );
    const read = sink.readBlob.bind(sink);
    vi.spyOn(sink, "readBlob").mockImplementation((path) =>
      path === roomToneWavPath(SESSION, PARTICIPANT)
        ? Promise.reject(new Error("locked"))
        : read(path),
    );
    const locked = mount(async () => sink);
    await waitFor(() =>
      expect(locked.result.current.phase).toBe("host-offline"),
    );
    expect(locked.result.current.localSegments).toEqual([keeper, tone]);
  });

  it("opens one sink and tries a failed open again", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const factory = vi
      .fn<() => Promise<ByteSink>>()
      .mockRejectedValueOnce(new Error("no storage"))
      .mockResolvedValue(sink);
    const { result } = mount(factory);
    await waitFor(() =>
      expect(result.current.phase).toBe("unreadable-storage"),
    );
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.phase).toBe("host-offline"));
    const [one, two] = await Promise.all([
      result.current.openSink(),
      result.current.openSink(),
    ]);
    expect(one).toBe(sink);
    expect(two).toBe(sink);
    expect(factory).toHaveBeenCalledTimes(2);
  });
});

describe("Pause", () => {
  it.each([
    ["a 503 whose body the abort cut off", new ApiError("gone", null, 503)],
    ["an answer", null],
  ])("survives %s arriving for a status asked before it", async (_, error) => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const asked = { settle: () => {}, count: 0 };
    const transport: RecordUploadTransport = {
      status: () =>
        new Promise((resolve, reject) => {
          asked.count += 1;
          asked.settle = () =>
            error ? reject(error) : resolve({ segments: [] });
        }),
      put: () => Promise.reject(new TypeError("offline")),
    };
    const options = { sinkFactory: async () => sink, transport };
    const { result } = renderHook(() =>
      useRecoveryUpload(bootstrap, "tok", options),
    );
    await waitFor(() => expect(asked.count).toBe(1));
    act(() => result.current.pause());
    await act(async () => asked.settle());
    expect(result.current.phase).toBe("paused");
  });
});
