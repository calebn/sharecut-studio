import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { videoSendRowCopy } from "../panels/videoSendCopy";
import { commandLocks } from "../test/commandLocks";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  JOURNAL_SUFFIX,
  patternBytes,
} from "../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../test/fakeSyncWorker";
import {
  scriptedUpload,
  statusRow,
  testUploader,
  videoSource,
} from "../test/videoSend";
import {
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
} from "./index";
import {
  audioReserveHeld,
  audioReservePath,
  rebuildAudioReserve,
} from "./keeper/audioReserve";
import { videoSendSummary } from "./videoSendStatus";

vi.mock("./keeper/audioReserve", { spy: true });

const GIB = 1024 ** 3;
const DIR = "Sharecut Recordings/s1/0/p1";
const PART_BYTES = 4000;

const adapter: VideoPreflightBrowserAdapter = {
  isNativeApp: () => false,
  probeWorkerMediaStreamTrackProcessor: async () => false,
  hasVideoEncoder: () => true,
  supportsWebCodecsH264: async () => true,
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
  persistStorage: async () => true,
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.mocked(audioReserveHeld).mockReset();
  vi.mocked(rebuildAudioReserve).mockReset();
  vi.mocked(audioReservePath).mockReset();
});

const mp4 = (segment: number) => `${DIR}/video-${String(segment)}.mp4`;

function part(segment: number) {
  const data = patternBytes(PART_BYTES, segment + 1);
  const source = videoSource(0, segment, {
    bytes: data.byteLength,
    sha256: bytesToHex(sha256(data)),
  });
  return { data, source };
}

type Row = ReturnType<typeof statusRow>;

/** The host has saved and checked this part, and it isn't on the timeline. */
const saved = (segment: number): Row =>
  statusRow(part(segment).source, "staged");

function device({
  parts = [0, 1, 2],
  locks = true,
}: {
  parts?: readonly number[];
  locks?: boolean;
} = {}) {
  vi.stubGlobal("navigator", locks ? { locks: commandLocks() } : {});
  const fs = createFakeSyncOpfs({ workerOnly: true });
  stubSyncWorkers(fs);
  for (const segment of parts) {
    const { data, source } = part(segment);
    fs.seed(mp4(segment), data);
    fs.seed(
      `${DIR}/video-${String(segment)}.json`,
      new TextEncoder().encode(
        JSON.stringify({ ...source.segment, state: "sent", atMs: 1 }),
      ),
    );
  }
  return fs;
}

const removals = (fs: FakeSyncOpfs) =>
  fs.log.filter(
    (op) =>
      op.startsWith("removeEntry ") &&
      !op.endsWith(JOURNAL_SUFFIX) &&
      op.endsWith(".mp4"),
  );

/** A take that records, on a disk that then has no room for one byte more. */
type Props = { roomStopped: boolean; online?: boolean };

async function recordingOnFullDisk(
  fs: FakeSyncOpfs,
  rows: () => Row[] | Promise<Row[]>,
) {
  const status = vi.fn(async () => ({ segments: await rows() }));
  const sending = vi.fn(async () => new Promise<never>(() => undefined));
  const uploader = testUploader(() => scriptedUpload(sending), {
    status,
    retryNow: () => undefined,
    wakeKey: "p1:one",
  });
  const hook = renderHook(
    ({ roomStopped, online = true }) =>
      useVideoKeeperCapture({
        roomStopped,
        enabled: true,
        sessionId: "s1",
        participantId: "p1",
        cameraGranted: true,
        adapter,
        opfsRoot: fs.root,
        keepSegmentRecords: true,
        uploader: online ? uploader : undefined,
      }),
    { initialProps: { roomStopped: false } as Props },
  );
  await waitFor(() => expect(hook.result.current.send?.checking).toBe(false));
  await act(async () => {
    await hook.result.current.startRecording();
  });
  fs.setCapacity(fs.usedBytes());
  status.mockClear();
  const data = patternBytes(PART_BYTES + 2000, 9);
  const write = async () => {
    let failure: unknown = null;
    await act(async () => {
      await hook.result.current
        .pushFragment({ data, durationSec: 2, ptsSec: 2 })
        .catch((error: unknown) => {
          failure = error;
        });
    });
    return failure;
  };
  const devices = () =>
    hook.result.current.send?.entries.flatMap((entry) =>
      entry.state === "sent" ? [entry.device] : [],
    );
  return { hook, status, sending, data, write, devices };
}

describe("a video write with no room left", () => {
  it("frees the oldest saved parts, no more than it needs, and writes all it had", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));

    expect(await take.write()).toBeNull();

    expect(removals(fs)).toEqual([
      `removeEntry ${mp4(0)}`,
      `removeEntry ${mp4(1)}`,
    ]);
    expect(fs.bytes(mp4(2))).toEqual(part(2).data);
    expect(fs.bytes(mp4(3))).toEqual(take.data);
    expect(take.devices()).toEqual(["removed", "removed", "held"]);
    expect(
      JSON.parse(
        new TextDecoder().decode(fs.bytes(`${DIR}/video-0.json`) ?? undefined),
      ),
    ).toMatchObject({ state: "sent", freed: true });
    expect(videoSendSummary(take.hook.result.current.send, null)).toMatchObject(
      { deviceCopy: "some", freedForRoom: true },
    );
    expect(take.hook.result.current.status?.phase).toBe("recording");
    expect(take.hook.result.current.status?.videoStopped).toBe(false);
  });

  it.each([
    ["the host has not saved", { state: "uploaded", on_host: false }],
    ["whose saved file changed", { on_host: false }],
    ["the host has other bytes for", { file_sha256: "0".repeat(64) }],
    ["the host has another length for", { byte_length: PART_BYTES - 1 }],
  ])("never frees a part %s", async (_, row) => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [
      { ...saved(0), ...row },
      saved(1),
      saved(2),
    ]);

    expect(await take.write()).toBeNull();

    expect(fs.bytes(mp4(0))).toEqual(part(0).data);
    expect(removals(fs)).toEqual([
      `removeEntry ${mp4(1)}`,
      `removeEntry ${mp4(2)}`,
    ]);
  });

  it("never frees a part whose file on the device is not what was recorded", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    fs.seed(mp4(0), patternBytes(PART_BYTES, 50));

    expect(await take.write()).toBeNull();

    expect(removals(fs)).toEqual([
      `removeEntry ${mp4(1)}`,
      `removeEntry ${mp4(2)}`,
    ]);
    expect(fs.exists(mp4(0))).toBe(true);
  });

  async function keepsEverything(
    fs: FakeSyncOpfs,
    take: Awaited<ReturnType<typeof recordingOnFullDisk>>,
    parts: readonly number[] = [0, 1, 2],
  ) {
    expect(await take.write()).toMatchObject({
      message: expect.stringContaining("almost out of space"),
    });
    expect(removals(fs)).toEqual([]);
    for (const segment of parts) {
      expect(fs.bytes(mp4(segment))).toEqual(part(segment).data);
    }
  }

  it("stops the video, keeping every part, when the host has saved none", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => []);
    await keepsEverything(fs, take);
  });

  it("keeps a part when the second answer no longer says the host has it", async () => {
    const fs = device({ parts: [0] });
    let asked = 0;
    const take = await recordingOnFullDisk(fs, () => [
      { ...saved(0), on_host: ++asked < 3 },
    ]);
    asked = 1;
    await keepsEverything(fs, take, [0]);
    expect(take.status).toHaveBeenCalledTimes(2);
    expect(take.devices()).toEqual(["held"]);
  });

  it("keeps every part when the host can't be asked", async () => {
    const fs = device();
    let down = false;
    const take = await recordingOnFullDisk(fs, () => {
      if (down) throw new Error("offline");
      return [0, 1, 2].map(saved);
    });
    down = true;
    await keepsEverything(fs, take);
  });

  it("keeps every part in a browser without Web Locks", async () => {
    const fs = device({ locks: false });
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    await keepsEverything(fs, take);
    expect(take.status).not.toHaveBeenCalled();
  });

  /** Audio has taken its room, and it can be kept again from the `after`th try. */
  function audioTookItsRoom(after: number) {
    let tries = 0;
    let held = false;
    vi.mocked(audioReservePath).mockReturnValue(".audio-reserve-p1");
    vi.mocked(audioReserveHeld).mockImplementation(async () => held);
    vi.mocked(rebuildAudioReserve).mockImplementation(async () => {
      tries += 1;
      held = tries >= after;
      return held ? "kept" : "no_room";
    });
  }

  /** A real worker refuses the write, and its one plain second try, then. */
  function refuseTwice(fs: FakeSyncOpfs) {
    const refuse = () => {
      throw new DOMException("no reserve", "QuotaExceededError");
    };
    fs.inject({ path: mp4(3), op: "write", run: refuse });
    fs.inject({ path: mp4(3), op: "write", run: refuse });
  }

  it("frees saved parts until audio's room is kept again, then writes", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    audioTookItsRoom(2);
    fs.setCapacity(fs.usedBytes() + PART_BYTES * 3);
    refuseTwice(fs);

    expect(await take.write()).toBeNull();

    expect(removals(fs)).toEqual([`removeEntry ${mp4(0)}`]);
    expect(rebuildAudioReserve).toHaveBeenCalledTimes(2);
    expect(fs.bytes(mp4(3))).toEqual(take.data);
    expect(take.hook.result.current.status?.videoStopped).toBe(false);
  });

  it("stops the video when audio's room can't be kept again", async () => {
    const fs = device({ parts: [0, 1, 2, 3] });
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2, 3].map(saved));
    audioTookItsRoom(Number.POSITIVE_INFINITY);

    expect(await take.write()).not.toBeNull();

    expect(removals(fs)).toEqual(
      [0, 1, 2].map((segment) => `removeEntry ${mp4(segment)}`),
    );
    expect(fs.bytes(mp4(3))).toEqual(part(3).data);
  });

  it("keeps audio's room again with no connection, and writes", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    audioTookItsRoom(1);
    fs.setCapacity(fs.usedBytes() + PART_BYTES * 3);
    refuseTwice(fs);
    take.hook.rerender({ roomStopped: false, online: false });

    expect(await take.write()).toBeNull();

    expect(removals(fs)).toEqual([]);
    expect(rebuildAudioReserve).toHaveBeenCalledTimes(1);
    expect(fs.bytes(mp4(3))).toEqual(take.data);
  });

  it("frees nothing where audio's room fits again as things are", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    audioTookItsRoom(1);
    fs.setCapacity(fs.usedBytes() + PART_BYTES * 3);
    refuseTwice(fs);

    expect(await take.write()).toBeNull();

    expect(removals(fs)).toEqual([]);
    expect(take.status).not.toHaveBeenCalled();
    expect(fs.bytes(mp4(3))).toEqual(take.data);
  });

  it("frees nothing when audio's room can't be written for another reason", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    vi.mocked(audioReserveHeld).mockResolvedValue(false);
    vi.mocked(rebuildAudioReserve).mockResolvedValue("gave_up");
    await keepsEverything(fs, take);
  });

  it("frees nothing once no room is kept for audio, as with the camera off", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => [0, 1, 2].map(saved));
    vi.mocked(audioReserveHeld).mockResolvedValue(false);
    await keepsEverything(fs, take);
  });

  it("stops asking about parts once the host no longer answers", async () => {
    const parts = [0, 1, 2, 3];
    const fs = device({ parts });
    let asked: number | null = null;
    const take = await recordingOnFullDisk(fs, () => {
      if (asked !== null && ++asked > 1) throw new Error("offline");
      return parts.map(saved);
    });
    asked = 0;
    await keepsEverything(fs, take, parts);
    expect(take.status).toHaveBeenCalledTimes(2);
  });

  it("writes nothing for audio's room when the host has saved no part", async () => {
    const fs = device();
    const take = await recordingOnFullDisk(fs, () => []);
    audioTookItsRoom(Number.POSITIVE_INFINITY);
    await keepsEverything(fs, take);
    expect(rebuildAudioReserve).toHaveBeenCalledTimes(1);
  });

  it.each(["failed", "land_failed", "refused"])(
    "never sends a freed part again, or says it is still here, once it reads %s",
    async (state) => {
      const fs = device({ parts: [0, 1] });
      let after = false;
      const take = await recordingOnFullDisk(fs, () =>
        [0, 1].map((segment) =>
          after ? { ...saved(segment), state, on_host: false } : saved(segment),
        ),
      );
      expect(await take.write()).toBeNull();
      after = true;
      take.status.mockClear();

      take.hook.rerender({ roomStopped: true });
      await waitFor(() => expect(take.status).toHaveBeenCalled());
      await act(async () => {
        await new Promise<void>((resolve) => setTimeout(resolve));
      });

      const freed = take.hook.result.current.send?.entries.find(
        (entry) => entry.segment === 0,
      );
      expect(freed).toMatchObject({ state: "sent", device: "removed" });
      expect(freed).not.toMatchObject({ unplaced: true });
      expect(take.sending).not.toHaveBeenCalled();
    },
  );

  const lost =
    "Some of your video is no longer on the host's computer as you sent it, and this device removed its copy to make room. Let the host know.";
  const has =
    "The host's computer has your video, so it no longer takes up space on this device.";
  const discarded =
    "The host discarded this take, so its video won't be added to the project.";

  it.each([
    ["staged", { state: "staged" }, has],
    ["not added", { state: "land_failed" }, has],
    ["discarded", { state: "discarded", on_host: false }, discarded],
    ["failed", { state: "failed", on_host: false }, lost],
    ["no longer on the host", { state: "land_failed", on_host: false }, lost],
  ])(
    "says what the host has of parts freed before a reload, once %s",
    async (_, row, line) => {
      const fs = device({ parts: [] });
      for (const segment of [0, 1]) {
        fs.seed(
          `${DIR}/video-${String(segment)}.json`,
          new TextEncoder().encode(
            JSON.stringify({
              ...part(segment).source.segment,
              state: "sent",
              atMs: 1,
              freed: true,
            }),
          ),
        );
      }
      const hook = renderHook(() =>
        useVideoKeeperCapture({
          roomStopped: true,
          enabled: true,
          sessionId: "s1",
          participantId: "p1",
          cameraGranted: true,
          adapter,
          opfsRoot: fs.root,
          keepSegmentRecords: true,
          uploader: testUploader(
            () => scriptedUpload(async () => new Promise<never>(() => {})),
            {
              status: async () => ({
                segments: [0, 1].map((segment) => ({
                  ...saved(segment),
                  ...row,
                })),
              }),
              wakeKey: "p1:one",
            },
          ),
        }),
      );
      const copy = () =>
        videoSendRowCopy(
          videoSendSummary(hook.result.current.send, null),
          false,
        );
      await waitFor(() => expect(copy()).toBe(line));
    },
  );
});
