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
import {
  type ByteSink,
  keeperMetaPath,
  MemorySink,
  roomToneWavPath,
} from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import { memoryUploadTransport, type RecordUploadTransport } from "./transport";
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
  it("counts pending audio locally but never offers it to the inbox or calls it saved", async () => {
    const sink = new MemorySink();
    const { wavPath } = await seedKeeper(sink);
    const file = keeperMetaPath(wavPath);
    await sink.write(
      file,
      new TextEncoder().encode(
        JSON.stringify({
          sessionId: SESSION,
          participantId: PARTICIPANT,
          takeIndex: 0,
          segmentIndex: 0,
          waiting: true,
          sampleRate: 48000,
          samplesWritten: 500,
          wallMs: 0,
          joinOffsetMs: 0,
        }),
      ),
    );
    const initial = new Map(sink.files);
    const transport = memoryUploadTransport();
    const put = vi.spyOn(transport, "put");
    const { result } = renderHook(() =>
      useRecoveryUpload(bootstrap, "tok", {
        sinkFactory: async () => sink,
        transport,
      }),
    );
    await waitFor(() => expect(result.current.phase).toBe("error"));
    expect(result.current.copyLimits).toMatchObject({
      waiting: true,
      available: false,
    });
    expect(result.current.localSegments).toEqual([]);
    expect(result.current.localSegmentCount).toBe(1);
    expect(result.current.hasLocalCopy).toBe(true);
    expect(put).not.toHaveBeenCalled();
    expect(sink.files).toEqual(initial);
  });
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

  it("does not wait for the room tone read", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink);
    const read = sink.readBlob.bind(sink);
    vi.spyOn(sink, "readBlob").mockImplementation((path) =>
      path === roomToneWavPath(SESSION, PARTICIPANT)
        ? new Promise<never>(() => {})
        : read(path),
    );
    const { result } = mount(async () => sink);
    await waitFor(() => expect(result.current.phase).toBe("host-offline"));
    expect(result.current.localSegments).toEqual([keeper, tone]);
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

describe("a discarded take", () => {
  it("is not sent again, and holds back no other take", async () => {
    const sink = new MemorySink();
    const { wavPath } = await seedKeeper(sink);
    await seedKeeper(sink, { takeIndex: 1 });
    const memory = memoryUploadTransport();
    const puts: number[] = [];
    const transport: RecordUploadTransport = {
      status: async () => {
        const { segments } = await memory.status();
        return {
          segments: segments.map((s) => ({
            ...s,
            participant_id: PARTICIPANT,
          })),
        };
      },
      put: async (args) => {
        puts.push(args.takeIndex);
        if (args.takeIndex === 0) {
          throw new ApiError("discarded", "take_discarded", 400);
        }
        return memory.put(args);
      },
    };
    const takes = [{ take_index: 1, recording_ms: 5_000, stopped_wall_ms: 1 }];
    const boot = { ...bootstrap, takes };
    const options = { sinkFactory: async () => sink, transport };
    const { result } = renderHook(() =>
      useRecoveryUpload(boot, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("saved"));
    expect(puts.filter((take) => take === 0)).toEqual([0]);
    expect(result.current.localSegments).toContainEqual(keeper);
    expect(sink.files.has(wavPath)).toBe(true);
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

describe("Pause while a saved file is being reclaimed", () => {
  const oneTake = bootstrap.takes;
  const twoTakes = [
    ...oneTake,
    { take_index: 1, recording_ms: 1000, stopped_wall_ms: 2000 },
  ];

  it.each([
    ["saved", "before sending", oneTake],
    ["different-browser", "before sending", twoTakes],
    ["saved", "after sending", oneTake],
    ["different-browser", "after sending", twoTakes],
  ])("ends %s, reclaiming %s", async (phase, when, takes) => {
    const sink = new MemorySink();
    const { wavPath } = await seedKeeper(sink);
    const host = memoryUploadTransport();
    let statuses = 0;
    const transport: RecordUploadTransport = {
      status: async () => {
        statuses += 1;
        const { segments } = await host.status();
        return {
          segments: segments.map((row) => ({
            ...row,
            participant_id: PARTICIPANT,
          })),
        };
      },
      put: (args) => host.put(args),
    };
    if (when === "before sending") {
      /* The host already holds it: send it once ahead of the page. */
      const ahead = {
        sinkFactory: async () => sink,
        transport: { ...transport, status: () => host.status() },
        verifyPollMs: 600_000,
      };
      const first = renderHook(() =>
        useRecoveryUpload(bootstrap, "tok", ahead),
      );
      await waitFor(() => expect(host.puts).toBeGreaterThan(0));
      await waitFor(() => expect(first.result.current.phase).toBe("verifying"));
      first.unmount();
    }
    const reclaimAt = when === "before sending" ? 1 : 2;
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let held = false;
    const hold =
      <A extends unknown[], R>(
        read: (path: string, ...rest: A) => Promise<R>,
      ) =>
      async (path: string, ...rest: A) => {
        if (path === wavPath && statuses >= reclaimAt) {
          held = true;
          await gate;
        }
        return read(path, ...rest);
      };
    sink.read = hold(sink.read.bind(sink));
    sink.readBlob = hold(sink.readBlob.bind(sink));
    const options = { sinkFactory: async () => sink, transport };
    const page = { ...bootstrap, takes };
    const { result } = renderHook(() =>
      useRecoveryUpload(page, "tok", options),
    );
    await waitFor(() => expect(held).toBe(true));
    act(() => result.current.pause());
    expect(result.current.phase).toBe("paused");
    release();
    await waitFor(() => expect(result.current.phase).toBe(phase));
    expect(await sink.read(wavPath)).toBeNull();
  });

  it("uses guest-safe error advice when recovery upload status fails with internals", async () => {
    const sink = new MemorySink();
    const transport: RecordUploadTransport = {
      status: () => Promise.reject(new Error("Upload failed: internal error")),
      put: () => Promise.reject(new Error("Upload failed: internal error")),
    };
    const { result } = renderHook(() =>
      useRecoveryUpload(bootstrap, "tok", {
        sinkFactory: async () => sink,
        transport,
        offlinePollMs: 600_000,
      }),
    );
    await waitFor(() => expect(result.current.phase).toBe("error"));
    expect(result.current.errorDetail).toBe(
      "Upload failed. Try again in a moment.",
    );
    expect(result.current.errorDetail).not.toContain("Commands and shortcuts");
  });
});

describe("confirmed no-audio recovery segments", () => {
  function load(
    indices: number[],
    withFile: boolean,
    storage: "ok" | "unreadable" | "offline" = "ok",
  ) {
    const sink = new MemorySink();
    const link: RecordRecoveryBootstrap = {
      ...bootstrap,
      takes: [
        {
          take_index: 0,
          recording_ms: 65_000,
          stopped_wall_ms: 1000,
          owed_segments: 2,
          excluded_segments: indices,
        },
      ],
      uploads: {
        segments: withFile
          ? [
              {
                participant_id: PARTICIPANT,
                take_index: 0,
                segment_index: 1,
                acked_parts: [0],
                file_ack: true,
              },
            ]
          : [],
      },
    };
    const put = vi.fn();
    const options = {
      sinkFactory: async () => {
        if (storage === "unreadable") throw new Error("unreadable");
        return sink;
      },
      transport: {
        status:
          storage === "offline"
            ? () => hostAway.status()
            : async () => link.uploads,
        put,
      },
    };
    return {
      ...renderHook(() => useRecoveryUpload(link, "tok", options)),
      put,
    };
  }
  for (const mode of ["ok", "offline", "unreadable"] as const) {
    it(
      "does not claim a saved WAV for exclusions alone with storage " + mode,
      async () => {
        const { result, put } = load([1, 0, 1], false, mode);
        await waitFor(() => expect(result.current.phase).toBe("no-takes"));
        expect(put).not.toHaveBeenCalled();
      },
    );
    it(
      "recognizes a verified file with a preceding exclusion with storage " +
        mode,
      async () => {
        const { result, put } = load([0], true, mode);
        await waitFor(() => expect(result.current.phase).toBe("saved"));
        expect(put).not.toHaveBeenCalled();
      },
    );
  }
  it("keeps a genuinely missing index outstanding despite duplicate exclusions", async () => {
    const { result } = load([1, 1], true);
    await waitFor(() => expect(result.current.phase).toBe("different-browser"));
  });

  it("still sends a complete local file when the host snapshot has a stale exclusion", async () => {
    const sink = new MemorySink();
    const { fileSha256 } = await seedKeeper(sink, { segmentIndex: 1 });
    const host = memoryUploadTransport();
    const transport: RecordUploadTransport = {
      status: async () => ({
        segments: (await host.status()).segments.map((row) => ({
          ...row,
          participant_id: PARTICIPANT,
        })),
      }),
      put: (args) => host.put(args),
    };
    const link: RecordRecoveryBootstrap = {
      ...bootstrap,
      takes: [
        {
          take_index: 0,
          recording_ms: 65_000,
          stopped_wall_ms: 1000,
          owed_segments: 2,
          excluded_segments: [0, 1],
        },
      ],
    };
    const options = { sinkFactory: async () => sink, transport };
    const { result } = renderHook(() =>
      useRecoveryUpload(link, "tok", options),
    );
    await waitFor(() => expect(result.current.phase).toBe("saved"));
    expect((await host.status()).segments).toMatchObject([
      { segment_index: 1, file_sha256: fileSha256, file_ack: true },
    ]);
  });
});
