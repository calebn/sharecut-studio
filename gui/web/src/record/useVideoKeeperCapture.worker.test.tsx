import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  type FakeSyncOpfsOptions,
} from "../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../test/fakeSyncWorker";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import { scriptedUpload, testUploader } from "../test/videoSend";
import {
  defaultBrowserVideoAdapter,
  type UseVideoKeeperCaptureOptions,
  useVideoKeeperCapture,
} from "./index";
import type { MediaRecorderLike } from "./keeper/browserVideoCapture";
import { concatBytes } from "./keeper/fmp4";

const DIR = "Sharecut Recordings/s1/0/p1";
const NOT_SAVED =
  "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on.";
const mp4 = (segment: number) => `${DIR}/video-${String(segment)}.mp4`;

const fragment = (index: number) =>
  fmp4Fragment({ startSec: index * 2, durationSec: 2, fill: index + 1 });
const first = concatBytes(fmp4Init(), fragment(0));
const two = concatBytes(first, fragment(1));

let started: ReturnType<typeof stubSyncWorkers> = [];

/** A guest's page: no sync access handle on it, one in its workers. */
function page(
  options: Pick<FakeSyncOpfsOptions, "writable">,
  worker?: { supported: boolean },
) {
  const fs = createFakeSyncOpfs({ workerOnly: true, ...options });
  vi.stubGlobal("navigator", { locks: commandLocks(), storage: fs.storage });
  started = stubSyncWorkers(fs, worker);
  return fs;
}

function camera() {
  const recorders: MediaRecorderLike[] = [];
  const createMediaRecorder = () => {
    let state = "inactive";
    const recorder: MediaRecorderLike = {
      get state() {
        return state;
      },
      ondataavailable: null,
      onerror: null,
      onstop: null,
      start: () => {
        state = "recording";
      },
      stop: () => {
        state = "inactive";
        recorder.onstop?.();
      },
    };
    recorders.push(recorder);
    return recorder;
  };
  const emit = (data: Uint8Array) =>
    act(async () => {
      recorders.at(-1)?.ondataavailable?.({
        data: {
          size: data.length,
          arrayBuffer: async () => data.slice().buffer,
        },
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
  return { recorders, createMediaRecorder, emit };
}

function mount(
  createMediaRecorder: () => MediaRecorderLike,
  extra: Partial<UseVideoKeeperCaptureOptions> = {},
) {
  const sent: Uint8Array[] = [];
  const uploader = testUploader(
    (source) =>
      scriptedUpload(async () => {
        sent.push(await source.read(0, source.segment.bytes));
        return "done" as const;
      }),
    { wakeKey: "p1:one" },
  );
  const isMediaRecorderTypeSupported = (mime: string) => mime === "video/mp4";
  const hook = renderHook(() =>
    useVideoKeeperCapture({
      enabled: true,
      sessionId: "s1",
      participantId: "p1",
      cameraGranted: true,
      keepSegmentRecords: true,
      uploader,
      adapter: {
        ...defaultBrowserVideoAdapter(),
        isMediaRecorderTypeSupported,
      },
      mediaStream: { getVideoTracks: () => [{ id: "cam" }] },
      captureFactories: { isMediaRecorderTypeSupported, createMediaRecorder },
      ...extra,
    }),
  );
  return { hook, sent };
}

type Hook = ReturnType<typeof mount>["hook"];
const start = (hook: Hook) =>
  act(async () => {
    await hook.result.current.startRecording();
  });
const stop = (hook: Hook) =>
  act(async () => {
    await hook.result.current.stopRecording();
  });
const recordOf = (fs: FakeSyncOpfs, segment: number) =>
  JSON.parse(
    new TextDecoder().decode(
      fs.bytes(`${DIR}/video-${String(segment)}.json`) ?? undefined,
    ) || "null",
  );

afterEach(() => {
  // The page keeps an idle worker, which would go on writing to this disk.
  for (const { worker } of started) worker.crash();
  vi.unstubAllGlobals();
});

describe("a guest's camera in a real page", () => {
  it.each([
    ["Safari before 26", false],
    ["Chrome and Safari 26", true],
  ])("is recorded, sealed and sent in %s", async (_name, writable) => {
    const fs = page({ writable });
    const cam = camera();
    const { hook, sent } = mount(cam.createMediaRecorder);
    await start(hook);
    expect(hook.result.current.tier).toBe("K3");
    await cam.emit(first);
    await cam.emit(fragment(1));
    expect(hook.result.current.status?.totalDurableBytes).toBe(two.length);
    await stop(hook);

    await waitFor(() => expect(sent).toEqual([two]));
    await waitFor(() =>
      expect(recordOf(fs, 0)).toMatchObject({
        state: "sent",
        bytes: two.length,
        sha256: bytesToHex(sha256(two)),
      }),
    );
    expect(fs.bytes(mp4(0))).toEqual(two);
    expect(fs.names(DIR)).toEqual(["video-0.json", "video-0.mp4"]);
    expect(fs.log.filter((op) => op.startsWith("writable."))).toEqual([]);
    expect(hook.result.current.error).toBeNull();
  });

  it("sends what a page of the older code left, and records beside it", async () => {
    const fs = page({ writable: false });
    const identity = {
      v: 1,
      take: 0,
      segment: 0,
      rung: "1080p30",
      startSec: 0,
    };
    fs.seed(mp4(0), concatBytes(two, fragment(2).subarray(0, 40)));
    fs.seed(
      `${DIR}/video-0.json`,
      new TextEncoder().encode(JSON.stringify({ ...identity, state: "open" })),
    );
    const cam = camera();
    const { hook, sent } = mount(cam.createMediaRecorder);
    await waitFor(() => expect(sent).toEqual([two]));
    await waitFor(() =>
      expect(recordOf(fs, 0)).toMatchObject({ state: "sent" }),
    );
    expect(fs.bytes(mp4(0))).toEqual(two);

    await start(hook);
    await cam.emit(first);
    await stop(hook);
    await waitFor(() => expect(sent).toEqual([two, first]));
    expect(fs.bytes(mp4(1))).toEqual(first);
  });

  it("says so when the first fragment cannot be written, and tries again with the camera", async () => {
    const fs = page({ writable: false });
    for (let i = 0; i < 2; i += 1) {
      fs.inject({
        path: mp4(0),
        op: "write",
        run: () => {
          throw new DOMException("full", "QuotaExceededError");
        },
      });
    }
    const cam = camera();
    const { hook, sent } = mount(cam.createMediaRecorder);
    await start(hook);
    await cam.emit(first);
    expect(hook.result.current.error).toBe(NOT_SAVED);
    expect(hook.result.current.status).toMatchObject({
      videoStopped: true,
      totalDurableBytes: 0,
    });
    expect(hook.result.current.send?.entries).toEqual([]);
    expect(cam.recorders[0]?.state).toBe("inactive");

    await stop(hook);
    await start(hook);
    expect(hook.result.current.error).toBeNull();
    await cam.emit(first);
    await stop(hook);
    await waitFor(() => expect(sent).toEqual([first]));
  });

  it("records again after a Stop whose segment could not be sealed", async () => {
    const fs = page({ writable: false });
    const cam = camera();
    const digests = vi
      .fn(async () => bytesToHex(sha256(first)))
      .mockRejectedValueOnce(new Error("no read"));
    const { hook, sent } = mount(cam.createMediaRecorder, {
      digestSha256: digests,
    });
    await start(hook);
    await cam.emit(first);
    await stop(hook);
    expect(hook.result.current.status?.phase).toBe("stopped");

    await start(hook);
    expect(hook.result.current.status?.phase).toBe("recording");
    await cam.emit(first);
    await stop(hook);
    expect(fs.bytes(mp4(1))).toEqual(first);
    await waitFor(() => expect(sent).toEqual([first, first]));
    expect(hook.result.current.status?.totalDurableBytes).toBe(
      2 * first.length,
    );
  });

  it("does not send a segment again after a Stop that comes when resume has sent it", async () => {
    const fs = page({ writable: false });
    const cam = camera();
    const { hook, sent } = mount(cam.createMediaRecorder, {
      digestSha256: vi
        .fn(async () => bytesToHex(sha256(first)))
        .mockRejectedValueOnce(new Error("no read")),
    });
    await start(hook);
    await cam.emit(first);
    for (let i = 0; i < 2; i += 1) {
      fs.inject({
        path: mp4(0),
        op: "write",
        run: () => {
          throw new DOMException("full", "QuotaExceededError");
        },
      });
    }
    await cam.emit(fragment(1));
    expect(hook.result.current.status?.videoStopped).toBe(true);
    await waitFor(() =>
      expect(recordOf(fs, 0)).toMatchObject({ state: "sent" }),
    );

    await stop(hook);
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(recordOf(fs, 0)).toMatchObject({ state: "sent" });
    hook.unmount();
    const reloaded = mount(cam.createMediaRecorder);
    await waitFor(() =>
      expect(reloaded.hook.result.current.send?.entries).toMatchObject([
        { state: "sent" },
      ]),
    );
    expect(sent).toEqual([first]);
    expect(reloaded.sent).toEqual([]);
  });

  // Last: a browser without sync access handles is remembered for the page.
  it("records audio only, and says why, where nothing can write video", async () => {
    const fs = page({ writable: false }, { supported: false });
    const cam = camera();
    const { hook } = mount(cam.createMediaRecorder);
    await start(hook);
    expect(hook.result.current.status).toMatchObject({
      tier: "K4",
      videoStopped: true,
      notices: [{ code: "audio_only_fallback" }],
    });
    expect(hook.result.current.preflight?.capabilities.k4Reason).toBe(
      "opfs_unavailable",
    );
    expect(cam.recorders).toEqual([]);
    expect(fs.names(DIR)).toEqual([]);
  });
});
