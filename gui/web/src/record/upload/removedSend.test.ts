import { describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import { fmp4Fragment, fmp4Init } from "../../test/fmp4Boxes";
import { PARTICIPANT, SESSION, seedKeeper } from "../../test/inbox/keeperRig";
import { roomWord } from "../../test/roomWord";
import { scriptedUpload, videoSource } from "../../test/videoSend";
import { ApiError } from "../../utils/apiError";
import { concatBytes } from "../keeper/fmp4";
import { observeStatus, received } from "../keeper/receipt";
import { KeeperSession } from "../keeper/session";
import { MemorySink } from "../keeper/store";
import { videoSegmentLockName } from "../keeper/videoKeeperWriterHelpers";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "./chunker";
import { planRemovedSend, sendRemovedRecording } from "./removedSend";
import {
  createRemovedVideo,
  type RemovedVideo,
  type RemovedVideoPlan,
} from "./removedVideo";
import {
  memoryUploadTransport,
  type RecordUploadPutArgs,
  type RecordUploadStatus,
} from "./transport";
import { KEEPER_BYTES_PER_MS } from "./trimKeeperWav";

type Grant = NonNullable<RecordUploadStatus["removed_send"]>;

const second = 1_000 * KEEPER_BYTES_PER_MS;

function grant(...takes: [number, number, number][]): Grant {
  return {
    expires_wall_ms: Number.MAX_SAFE_INTEGER,
    takes: takes.map(([take_index, limit_ms, total_ms]) => ({
      take_index,
      limit_ms,
      total_ms,
      cut_running: true,
      pauses: [],
    })),
    discarded_takes: [],
  };
}

function removedGuestHost(
  removed: Grant | null,
  refuse: (args: RecordUploadPutArgs) => ApiError | null = () => null,
) {
  const memory = memoryUploadTransport();
  const puts: RecordUploadPutArgs[] = [];
  return {
    puts,
    memory,
    transport: {
      async status() {
        const status = await memory.status();
        return {
          session_id: SESSION,
          segments: status.segments.map((row) => ({
            ...row,
            participant_id: PARTICIPANT,
          })),
          removed_send: removed,
        };
      },
      async put(args: RecordUploadPutArgs) {
        const refusal = refuse(args);
        if (refusal) throw refusal;
        puts.push(args);
        return memory.put(args);
      },
    },
  };
}

function deviceVideo(
  over: Partial<RemovedVideoPlan> = {},
  taken = true,
): RemovedVideo {
  return {
    plan: async () => ({
      send: [],
      held: [],
      whole: new Set(),
      unsent: 0,
      cutShort: false,
      lastTakeIndex: -1,
      ...over,
    }),
    send: async (source, _signal, onStored) => {
      onStored(source.segment.bytes);
      return taken;
    },
  };
}

function run(
  sink: MemorySink,
  transport: ReturnType<typeof removedGuestHost>["transport"],
  video: RemovedVideo = deviceVideo(),
) {
  const watch = { onFiles: vi.fn(), onProgress: vi.fn() };
  const result = sendRemovedRecording({
    video,
    sink,
    transport,
    participantId: PARTICIPANT,
    signal: new AbortController().signal,
    watch,
  });
  return { result, watch };
}

const send = async (
  sink: MemorySink,
  transport: ReturnType<typeof removedGuestHost>["transport"],
) => (await run(sink, transport).result).kind;

const bytesSent = (puts: RecordUploadPutArgs[], take = 0, segment = 0) =>
  puts
    .filter((p) => p.takeIndex === take && p.segmentIndex === segment)
    .reduce((sum, p) => sum + p.data.byteLength, 0);

describe("sendRemovedRecording", () => {
  it.each([false, true])(
    "reconciles waiting PCM before a removed send, missed pause %s",
    async (paused) => {
      const sink = new MemorySink();
      const session = new KeeperSession(sink);
      const clock = vi.spyOn(performance, "now").mockReturnValue(100);
      const start = received(roomWord(SESSION, 0));
      const take = start.takes![0]!;
      const wall = take.session_start_wall_ms;
      take.consented_participant_ids = [PARTICIPANT];
      take.consent_windows = {
        [PARTICIPANT]: [{ start_wall_ms: wall, end_wall_ms: null }],
      };
      const base = performance.timeOrigin + 100;
      observeStatus(start, base);
      clock.mockRestore();
      session.hear(start, base);
      await session.apply(
        {
          sessionId: SESSION,
          participantId: PARTICIPANT,
          takeIndex: 0,
          role: "guest",
          consented: true,
          roomState: "recording",
          recordingMs: 0,
          streamAvailable: true,
          muted: false,
        },
        base,
      );
      for (let n = 0; n < 3; n++)
        session.push(
          new Float32Array(480).fill((n + 1) / 8),
          48000,
          base + n * 10,
        );
      await session.dispose(base + 30);
      const before = new Map(sink.files);
      const old = removedGuestHost(grant([0, 20, 520]));
      expect(await send(sink, old.transport)).toBe("unsent");
      expect(old.puts).toEqual([]);
      expect(sink.files).toEqual(before);
      const current = grant([0, 20, 520]);
      const cutoff = wall + (paused ? 30 : 20);
      current.takes[0]!.pauses = paused ? [{ at_ms: 10, length_ms: 10 }] : [];
      current.takes[0]!.timing = {
        session_start_wall_ms: wall,
        stopped_wall_ms: cutoff,
        pauses: paused
          ? [{ seq: 0, pause_wall_ms: wall + 10, resume_wall_ms: wall + 20 }]
          : [],
        consent_windows: {
          [PARTICIPANT]: [{ start_wall_ms: wall, end_wall_ms: cutoff }],
        },
      };
      const host = removedGuestHost(current);
      expect(await send(sink, host.transport)).toBe("saved");
      const data = new Uint8Array(host.puts.flatMap((p) => [...p.data]));
      const pcm = new Int16Array(data.buffer);
      expect(pcm).toHaveLength(960);
      expect(pcm.slice(0, 480)).toEqual(new Int16Array(480).fill(4096));
      expect(pcm.slice(480)).toEqual(
        new Int16Array(480).fill(paused ? 12288 : 8192),
      );
      expect(host.memory.joinOffsets).toEqual(paused ? [0, 10] : [0]);
      const after = new Map(sink.files);
      const sent = host.puts.length;
      expect(await send(sink, host.transport)).toBe("saved");
      expect(host.puts).toHaveLength(sent);
      expect(sink.files).toEqual(after);
    },
  );

  it("sends up to the cut and leaves the device file byte-identical", async () => {
    const sink = new MemorySink();
    const { wavPath, wav } = await seedKeeper(sink, {
      pcmLength: 3 * second,
      joinOffsetMs: 1_000,
      clippingRegions: [
        { startMs: 100, endMs: 200 },
        { startMs: 1_400, endMs: 1_600 },
        { startMs: 2_000, endMs: 2_100 },
      ],
    });
    const before = wav.slice();
    const { transport, puts } = removedGuestHost(grant([0, 2_500, 2_500]));

    expect(await send(sink, transport)).toBe("saved");

    expect(bytesSent(puts)).toBe(1.5 * second);
    expect(puts.at(-1)?.clippingRegions).toEqual([
      { startMs: 100, endMs: 200 },
      { startMs: 1_400, endMs: 1_500 },
    ]);
    expect(await sink.read(wavPath)).toEqual(before);
  });

  it("is none without a grant, and without recordings", async () => {
    const sink = new MemorySink();
    expect(
      await send(sink, removedGuestHost(grant([0, 1_000, 1_000])).transport),
    ).toBe("none");
    await seedKeeper(sink, { pcmLength: second });
    const refused = removedGuestHost(null);
    expect(await send(sink, refused.transport)).toBe("none");
    expect(refused.puts).toEqual([]);
  });

  it.each(["a part", "the status"])(
    "throws when %s says the host refused them, rather than call it unsent",
    async (where) => {
      const sink = new MemorySink();
      await seedKeeper(sink, { pcmLength: second });
      const refusal = new ApiError("no", "record_removed_refused", 403);
      const host = removedGuestHost(
        grant([0, 1_000, 1_000]),
        where === "a part" ? () => refusal : undefined,
      );
      if (where === "the status") {
        const status = host.transport.status;
        let reads = 0;
        host.transport.status = async () => {
          reads += 1;
          if (reads > 1) throw refusal;
          return status();
        };
      }
      await expect(run(sink, host.transport).result).rejects.toBe(refusal);
    },
  );

  it("sends the other takes past a refused file and a take with no grant", async () => {
    const sink = new MemorySink();
    for (const takeIndex of [0, 1, 2]) {
      await seedKeeper(sink, { takeIndex, pcmLength: second });
    }
    const { transport, puts } = removedGuestHost(
      grant([1, 1_000, 1_000], [2, 1_000, 1_000]),
      (args) =>
        args.takeIndex === 1
          ? new ApiError("refused", "record_consent_required", 403)
          : null,
    );

    expect(await send(sink, transport)).toBe("unsent");

    expect(puts.map((p) => p.takeIndex)).toEqual([2]);
  });

  it("stops at once when the grant ends", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second });
    await seedKeeper(sink, { segmentIndex: 1, pcmLength: second });
    const { transport } = removedGuestHost(
      grant([0, 9_000, 9_000]),
      () => new ApiError("gone", "invalid_lease", 403),
    );

    await expect(send(sink, transport)).rejects.toThrow("gone");
  });

  it("sends a shorter file from the first part over parts held for the longer one", async () => {
    const sink = new MemorySink();
    const part = RECORD_UPLOAD_PART_PCM_BYTES;
    await seedKeeper(sink, { pcmLength: 3 * part });
    const { transport, puts, memory } = removedGuestHost(
      grant([0, Math.floor((2 * part) / KEEPER_BYTES_PER_MS), 600_000]),
    );
    const held = await transport.status();
    vi.spyOn(transport, "status").mockResolvedValueOnce({
      ...held,
      segments: [
        {
          take_index: 0,
          participant_id: PARTICIPANT,
          segment_index: 0,
          acked_parts: [0],
          expected_parts: 3,
          file_ack: false,
          landed: false,
          land_failed: false,
          file_sha256: null,
          byte_length: null,
        },
      ],
    });

    expect(await send(sink, transport)).toBe("saved");

    expect(puts.map((p) => [p.partSeq, p.expectedParts])).toEqual([
      [0, 2],
      [1, 2],
    ]);
    expect(memory.puts).toBe(2);
  });

  it("finishes a file a crash left open before sending it", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second, complete: false });
    const { transport, puts } = removedGuestHost(grant([0, 9_000, 9_000]));

    expect(await send(sink, transport)).toBe("saved");
    expect(bytesSent(puts)).toBe(second);
  });
});

describe("planRemovedSend", () => {
  const file = (segmentIndex: number, joinOffsetMs: number, ms: number) => ({
    takeIndex: 0,
    segmentIndex,
    wavPath: `${segmentIndex}.wav`,
    state: "complete" as const,
    byteLength: 44 + ms * KEEPER_BYTES_PER_MS,
    joinOffsetMs,
  });

  it("holds the take to its total, counting what the host already has", () => {
    const rows = [
      {
        take_index: 0,
        participant_id: PARTICIPANT,
        segment_index: 0,
        acked_parts: [0],
        file_ack: true,
        byte_length: 44 + second,
      },
    ];
    const plan = planRemovedSend(
      [file(0, 0, 1_000), file(1, 1_000, 2_000), file(2, 3_000, 2_000)],
      grant([0, 9_000, 4_000]),
      rows,
      PARTICIPANT,
    );
    expect(plan.refused).toBe(0);
    expect(plan.send.map((item) => [item.segmentIndex, item.bytes])).toEqual([
      [1, 2 * second],
      [2, second],
    ]);
  });

  it("leaves out what starts past the cut without calling it refused", () => {
    const plan = planRemovedSend(
      [file(0, 5_000, 1_000)],
      grant([0, 5_000, 5_000]),
      [],
      PARTICIPANT,
    );
    expect(plan).toEqual({ send: [], refused: 0 });
  });
});

const missedPause = (): Grant => {
  const paused = grant([0, 5_000, 5_500]);
  for (const take of paused.takes)
    take.pauses = [{ at_ms: 3_000, length_ms: 10_000 }];
  return paused;
};

describe("a pause the page missed", () => {
  it("sends both sides of it, lines them up, and a second pass sends nothing", async () => {
    const sink = new MemorySink();
    const { wav } = await seedKeeper(sink, { pcmLength: 18 * second });
    const { transport, puts } = removedGuestHost(missedPause());
    expect(await send(sink, transport)).toBe("saved");
    expect(
      puts.map((p) => [p.segmentIndex, p.joinOffsetMs, p.data.byteLength]),
    ).toEqual([
      [0, 0, 3 * second],
      [1, 3_000, 2 * second],
    ]);
    expect(puts[1]?.data).toEqual(
      wav.subarray(44 + 13 * second, 44 + 15 * second),
    );
    expect(await send(sink, transport)).toBe("saved");
    expect(puts).toHaveLength(2);
  });

  it("resumes with the second side when only the first arrived", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: 18 * second });
    let refuse = true;
    const { transport, puts } = removedGuestHost(missedPause(), (a) =>
      refuse && a.segmentIndex === 1 ? new ApiError("x", "y", 400) : null,
    );
    expect(await send(sink, transport)).toBe("unsent");
    refuse = false;
    expect(await send(sink, transport)).toBe("saved");
    expect(puts.map((p) => p.segmentIndex)).toEqual([0, 1]);
  });

  it("never reuses the index of a reclaimed segment", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: 18 * second });
    const { wavPath } = await seedKeeper(sink, {
      segmentIndex: 1,
      pcmLength: second,
      joinOffsetMs: 4_000,
    });
    await sink.remove(wavPath);
    const { transport, puts } = removedGuestHost(missedPause());
    expect(await send(sink, transport)).toBe("saved");
    expect(puts.map((p) => p.segmentIndex)).toEqual([0, 2]);
  });
});

describe("a take the guest has no grant for", () => {
  const seedTwoTakes = async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { takeIndex: 0, pcmLength: second });
    await seedKeeper(sink, { takeIndex: 1, pcmLength: second });
    return sink;
  };

  it("owes nothing when the host discarded it", async () => {
    const sink = await seedTwoTakes();
    const { transport, puts } = removedGuestHost({
      ...grant([1, 1_000, 1_000]),
      discarded_takes: [0],
    });
    expect(await send(sink, transport)).toBe("saved");
    expect(puts.map((p) => p.takeIndex)).toEqual([1]);
  });

  it("is unsent when the host did not discard it", async () => {
    const sink = await seedTwoTakes();
    const { transport, puts } = removedGuestHost(grant([1, 1_000, 1_000]));
    expect(await send(sink, transport)).toBe("unsent");
    expect(puts.map((p) => p.takeIndex)).toEqual([1]);
  });
});

describe("a removed guest's video beside the audio", () => {
  const host = () => removedGuestHost(grant([0, 9_000, 9_000])).transport;
  const part = videoSource(0, 0, { bytes: 100 });
  const oneSegment = {
    send: [part],
    whole: new Set(["0:0"]),
    lastTakeIndex: 0,
  };

  it("sends video when this device holds no audio", async () => {
    const { result, watch } = run(
      new MemorySink(),
      host(),
      deviceVideo(oneSegment),
    );

    expect(await result).toEqual({
      kind: "saved",
      videoCutShort: false,
      videoHeld: new Set(["0:0"]),
    });
    expect(watch.onFiles).toHaveBeenCalledWith({
      sessionId: SESSION,
      lastTakeIndex: 0,
      hasVideo: true,
      hasAudio: false,
    });
    expect(watch.onProgress).toHaveBeenLastCalledWith(100, 100);
  });

  it("counts both in one total", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second });
    const { result, watch } = run(sink, host(), deviceVideo(oneSegment));

    await result;

    expect(watch.onProgress).toHaveBeenLastCalledWith(
      second + 100,
      second + 100,
    );
  });

  it("asks whether the host refused them when only a video part is turned down", async () => {
    const refusal = new ApiError("no", "record_removed_refused", 403);
    const transport = host();
    const status = transport.status;
    let reads = 0;
    transport.status = async () => {
      reads += 1;
      if (reads > 1) throw refusal;
      return status();
    };
    await expect(
      run(new MemorySink(), transport, deviceVideo(oneSegment, false)).result,
    ).rejects.toBe(refusal);
  });

  it("is saved with the end cut when a part of the video went", async () => {
    const video = deviceVideo({
      send: [part],
      cutShort: true,
      lastTakeIndex: 0,
    });
    expect(await run(new MemorySink(), host(), video).result).toEqual({
      kind: "saved",
      videoCutShort: true,
      videoHeld: new Set(),
    });
  });

  it.each([
    [
      "none of it could be cut",
      deviceVideo({ cutShort: true, lastTakeIndex: 0 }),
    ],
    ["the host refused it", deviceVideo(oneSegment, false)],
    ["a part has no way out", deviceVideo({ unsent: 1, lastTakeIndex: 0 })],
  ])("is unsent, though the audio went, when %s", async (_name, video) => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second });
    expect(await run(sink, host(), video).result).toMatchObject({
      kind: "unsent",
      videoUnsent: true,
      audio: true,
    });
  });

  it("says this device holds no audio when only its video is unsent", async () => {
    expect(
      await run(new MemorySink(), host(), deviceVideo(oneSegment, false))
        .result,
    ).toMatchObject({ kind: "unsent", videoUnsent: true, audio: false });
  });

  it("says the video is not what is missing when only audio is", async () => {
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second, takeIndex: 1 });
    expect(await run(sink, host()).result).toMatchObject({
      kind: "unsent",
      videoUnsent: false,
    });
  });
});

describe("a video segment another holder has locked", () => {
  function lockedSegment() {
    const fs = createFakeSyncOpfs({ writable: true });
    const locks = commandLocks();
    const file = concatBytes(
      fmp4Init(),
      fmp4Fragment({ startSec: 0, durationSec: 2, fill: 1 }),
    );
    const base = `Sharecut Recordings/${SESSION}/0/${PARTICIPANT}/video-0`;
    fs.seed(`${base}.mp4`, file);
    fs.seed(
      `${base}.json`,
      new TextEncoder().encode(
        JSON.stringify({
          v: 1,
          take: 0,
          segment: 0,
          rung: "1080p30",
          startSec: 0,
          state: "sealed",
          bytes: file.byteLength,
          durationSec: 2,
          sha256: "a".repeat(64),
        }),
      ),
    );
    let release: () => void = () => undefined;
    void locks.request(
      videoSegmentLockName(SESSION, 0, PARTICIPANT, 0),
      () => new Promise<void>((resolve) => (release = resolve)),
    );
    const video = createRemovedVideo({
      participantId: PARTICIPANT,
      uploader: {
        handler: () =>
          scriptedUpload(
            async () => "done",
            () => file.byteLength,
          ),
      },
      openRoot: async () => fs.root,
      locks,
    });
    return { video, bytes: file.byteLength, release: () => release() };
  }

  it("does not hold the audio back", async () => {
    const h = lockedSegment();
    const sink = new MemorySink();
    await seedKeeper(sink, { pcmLength: second });
    const { transport, puts } = removedGuestHost(grant([0, 9_000, 9_000]));
    const { result, watch } = run(sink, transport, h.video);

    await vi.waitFor(() => expect(puts).toHaveLength(1));
    expect(watch.onFiles.mock.calls).toEqual([
      [
        {
          sessionId: SESSION,
          lastTakeIndex: 0,
          hasVideo: false,
          hasAudio: true,
        },
      ],
    ]);
    h.release();

    expect(await result).toMatchObject({ kind: "saved" });
    expect(watch.onFiles).toHaveBeenLastCalledWith({
      sessionId: SESSION,
      lastTakeIndex: 0,
      hasVideo: true,
      hasAudio: true,
    });
    expect(watch.onProgress).toHaveBeenLastCalledWith(
      second + h.bytes,
      second + h.bytes,
    );
  });

  it("says nothing is here only once the video has been read", async () => {
    const h = lockedSegment();
    const { transport } = removedGuestHost(grant([0, 9_000, 9_000]));
    const { result, watch } = run(new MemorySink(), transport, h.video);
    const settled = vi.fn();
    void result.then(settled);

    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(settled).not.toHaveBeenCalled();
    expect(watch.onFiles).not.toHaveBeenCalled();
    h.release();

    expect(await result).toMatchObject({ kind: "saved" });
  });
});
