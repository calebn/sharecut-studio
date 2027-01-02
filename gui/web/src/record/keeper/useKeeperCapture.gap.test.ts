import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { recordSnapshot } from "../../test/fixtures";
import type { RecordRoomState, RecordSnapshot, TakeState } from "../types";
import { KEEPER_SAMPLE_RATE } from "./pcm";
import { reconcileInventory } from "./reconcile";
import { createOpfsSink, type KeeperMeta, MemorySink } from "./store";
import { useKeeperCapture } from "./useKeeperCapture";

const mic = vi.hoisted(() => ({ emit: (_pcm: Float32Array) => {} }));
vi.mock("./graph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./graph")>()),
  subscribeMicPcm: async (
    _stream: MediaStream,
    onPcm: (pcm: Float32Array, rate: number, capturedAt: number) => void,
  ) => {
    mic.emit = (pcm) =>
      onPcm(pcm, 48_000, performance.timeOrigin + performance.now());
    return { stop: () => undefined, resume: async () => "running" };
  },
}));
vi.mock("./store", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./store")>()),
  createOpfsSink: vi.fn(),
}));

/** The room's wall clock when the take starts; this computer's is an hour and a bit behind. */
const START = 1_700_000_000_000;
const CLOCK_OFF = -3_700_000;

/** A guest's page and a room, on one true time that starts with the take. */
async function room() {
  let t = 0;
  let clockOff = CLOCK_OFF;
  vi.spyOn(Date, "now").mockImplementation(() => START + t + clockOff);
  // Inject the same discontinuities into the simulated capture clock as the local clock.
  vi.spyOn(performance, "now").mockImplementation(
    () => Date.now() - performance.timeOrigin,
  );
  const sink = new MemorySink();
  vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
  const take: TakeState = {
    take_index: 0,
    session_start_wall_ms: START,
    session_start_iso: "",
    pauses: [],
    consented_participant_ids: ["p_g"],
  };
  let state: RecordRoomState = "recording";
  /** What the server sends now: the page may get it later. */
  const word = (): RecordSnapshot => {
    const pausedMs = take.pauses.reduce(
      (sum, p) => sum + (p.resume_wall_ms ?? START + t) - p.pause_wall_ms,
      0,
    );
    return recordSnapshot({
      state,
      recording_ms: state === "stopped" ? 0 : t - pausedMs,
      server_time_ns: (START + t) * 1e6,
      takes: [structuredClone(take)],
    });
  };
  const newStream = () => ({ getTracks: () => [] }) as unknown as MediaStream;
  let props = { snapshot: word(), stream: newStream() as MediaStream | null };
  let reported = 0;
  const hook = renderHook(
    ({ snapshot, stream }: typeof props) =>
      useKeeperCapture({
        role: "guest",
        participantId: "p_g",
        muted: false,
        consented: true,
        enabled: true,
        stream,
        snapshot,
        // The room keeps the highest count it was told.
        reportSegments: (_take, segments) => {
          reported = Math.max(reported, segments);
        },
      }),
    { initialProps: props },
  );
  await waitFor(() => expect(hook.result.current.recordingLocally).toBe(true));
  const settle = () =>
    act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5));
    });
  return {
    word,
    reconcile: () =>
      reconcileInventory(sink, props.snapshot.session_id, "p_g", [take]),
    settle,
    hear: async (snapshot = word()) => {
      props = { ...props, snapshot };
      hook.rerender(props);
      await settle();
    },
    mic: async (on: boolean) => {
      props = { ...props, stream: on ? newStream() : null };
      hook.rerender(props);
      await settle();
    },
    reported: () => reported,
    speak: (seconds: number) => {
      act(() => {
        for (let i = 0; i < seconds; i++) {
          mic.emit(new Float32Array(KEEPER_SAMPLE_RATE).fill(0.1));
          t += 1_000;
        }
      });
    },
    sleep: (seconds: number) => {
      t += seconds * 1_000;
    },
    setClock: (seconds: number) => {
      clockOff += seconds * 1_000;
    },
    pause: () => {
      state = "paused";
      take.pauses.push({
        seq: take.pauses.length,
        pause_wall_ms: START + t,
        resume_wall_ms: null,
      });
    },
    resume: () => {
      state = "recording";
      const open = take.pauses.at(-1);
      if (open) open.resume_wall_ms = START + t;
    },
    stop: () => {
      state = "stopped";
      take.stopped_wall_ms = START + t;
    },
    unmount: async () => {
      hook.unmount();
      await settle();
    },
    /** Index, start (s) and length (s) of each file that is finished; of an unfinished one, its start. */
    files: () => {
      expect(hook.result.current.error).toBeNull();
      return [...sink.files]
        .filter(([path]) => path.endsWith(".json"))
        .map(
          ([, bytes]): KeeperMeta =>
            JSON.parse(new TextDecoder().decode(bytes)),
        )
        .sort((a, b) => a.segmentIndex - b.segmentIndex)
        .map((m) => [
          m.segmentIndex,
          m.joinOffsetMs / 1000,
          "excluded" in m
            ? "excluded"
            : m.complete
              ? m.samplesWritten / KEEPER_SAMPLE_RATE
              : "open",
        ]);
    },
  };
}

describe("where a file starts after a gap", () => {
  afterEach(() => vi.restoreAllMocks());

  it("is measured before a Pause that is the first word cuts it", async () => {
    const r = await room();
    r.speak(10);
    r.pause();
    r.sleep(40);
    r.resume();
    r.sleep(20);
    r.speak(15);
    r.pause();
    r.speak(2);
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 30, 15],
    ]);
  });

  it("is measured when Stop is the first word", async () => {
    const r = await room();
    r.speak(10);
    r.pause();
    r.sleep(40);
    r.resume();
    r.sleep(20);
    r.speak(15);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 30, 15],
    ]);
  });

  it("is not where an old word puts it that was held up with the page", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(2);
    const old = r.word();
    r.sleep(58);
    r.speak(3);
    await r.hear(old);
    r.speak(1);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 70, 9],
    ]);
  });

  it("is not where an old word puts it that comes before the sound", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(5);
    const old = r.word();
    r.sleep(55);
    await r.hear(old);
    r.speak(1);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 70, 6],
    ]);
  });

  it("loses nothing to an old Pause, and waits for the next word to finish", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(2);
    r.pause();
    r.sleep(5);
    const old = r.word();
    r.sleep(23);
    r.resume();
    r.sleep(30);
    r.speak(3);
    await r.hear(old);
    expect(r.files()).toEqual([
      [0, 0, "open"],
      [1, 12, "open"],
    ]);
    await r.hear();
    r.speak(4);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 42, 3],
      [2, 45, 4],
    ]);
  });

  it("keeps counted indices without any audio from the middle of a pause", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(10);
    r.pause();
    r.sleep(40);
    r.speak(2);
    r.sleep(2);
    r.speak(3);
    await r.settle();
    expect(r.reported()).toBe(3);
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 20, "excluded"],
      [2, 20, "excluded"],
    ]);
    r.stop();
    await r.hear();
    expect(r.reported()).toBe(r.files().length);
  });

  it("is not sure of an old word the room sent twice, or of two said close together", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(5);
    r.pause();
    r.sleep(20);
    const old = [r.word(), r.word()];
    r.sleep(0.6);
    old.push(r.word());
    r.sleep(9.4);
    r.resume();
    r.sleep(25);
    r.speak(8);
    for (const word of old) await r.hear(word);
    await r.hear();
    r.speak(4);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 40, 8],
      [2, 48, 4],
    ]);
  });

  it("is not sure of a Pause that comes after two older words from before it", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(5);
    const old = [r.word(), r.word()];
    r.sleep(2);
    r.pause();
    r.sleep(1);
    old.push(r.word());
    r.sleep(22);
    r.resume();
    r.sleep(30);
    r.speak(3);
    for (const word of old) await r.hear(word);
    await r.hear();
    r.speak(4);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 47, 3],
      [2, 50, 4],
    ]);
  });

  it("is put right with a new file once a pause it began in proves to be over", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(10);
    r.pause();
    r.sleep(35);
    r.speak(5);
    r.resume();
    r.speak(2);
    await r.hear();
    r.speak(20);
    r.stop();
    await r.hear();
    await r.reconcile();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 20, 2],
      [2, 22, 20],
    ]);
  });

  it("is put right after a pause and Resume in the middle that went unheard", async () => {
    const r = await room();
    r.speak(10);
    r.pause();
    r.speak(20);
    r.resume();
    r.speak(5);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    await r.reconcile();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 15, 5],
      [2, 10, 5],
    ]);
  });

  it.each([true, false])(
    "leaves the file before it to be cut at a pause it ran into (over by then: %s)",
    async (over) => {
      const r = await room();
      r.speak(10);
      r.pause();
      r.speak(5);
      r.sleep(30);
      if (over) r.resume();
      r.speak(2);
      await r.settle();
      expect(r.files()).toEqual([
        [0, 0, "open"],
        [1, 45, "open"],
      ]);
      await r.hear();
      if (!over) {
        r.resume();
        await r.hear();
      }
      r.speak(3);
      r.stop();
      await r.hear();
      expect(r.files()).toEqual(
        over
          ? [
              [0, 0, 10],
              [1, 10, 5],
            ]
          : [
              [0, 0, 10],
              [1, 10, "excluded"],
              [2, 10, 3],
            ],
      );
    },
  );

  it("is right when the microphone is back before the room is heard", async () => {
    const r = await room();
    r.speak(10);
    await r.mic(false);
    r.sleep(5);
    r.pause();
    r.sleep(40);
    r.resume();
    r.sleep(15);
    await r.mic(true);
    r.speak(3);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 30, 8],
    ]);
  });

  it("does not lose what was said after a Resume the page hears late", async () => {
    const r = await room();
    r.speak(10);
    await r.hear();
    r.pause();
    const pause = r.word();
    r.speak(2);
    r.resume();
    const resume = r.word();
    // The page was blocked: both words come now, one after the other.
    r.speak(8);
    await r.hear(pause);
    await r.hear(resume);
    r.speak(1);
    await r.hear();
    r.stop();
    await r.hear();
    await r.reconcile();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 18, 1],
      [2, 10, 8],
    ]);
  });

  it("waits for the next word to cut a take that is paused at once", async () => {
    const r = await room();
    r.speak(2);
    r.pause();
    const pause = r.word();
    r.speak(1);
    await r.hear(pause);
    expect(r.files()).toEqual([[0, 0, "open"]]);
    r.sleep(4);
    await r.hear();
    expect(r.files()).toEqual([[0, 0, 2]]);
  });

  it("is right for an ended file when the clock is set back in the next one", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(60);
    r.setClock(10);
    r.speak(3);
    r.sleep(2);
    r.speak(1);
    r.setClock(-10);
    r.speak(2);
    await r.hear();
    r.speak(3);
    await r.hear();
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 70, 3],
      [2, 75, 6],
    ]);
  });

  it("keeps a whole file whose place is unsure when the page closes", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(2);
    r.pause();
    r.sleep(5);
    const old = r.word();
    r.sleep(23);
    r.resume();
    r.sleep(30);
    r.speak(3);
    await r.hear(old);
    await r.unmount();
    expect(r.files()[1]).toEqual([1, 12, "open"]);
    r.stop();
    await r.reconcile();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 42, 3],
    ]);
  });

  it("is right when the clock is set forward and Pause is the first word", async () => {
    const r = await room();
    r.speak(10);
    r.setClock(3_600);
    r.speak(3);
    r.pause();
    await r.hear();
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 10, 3],
    ]);
  });

  it("is right when the clock wakes an hour ahead and is set back before the room is heard", async () => {
    const r = await room();
    r.speak(10);
    r.sleep(60);
    r.setClock(3_600);
    r.speak(2);
    r.setClock(-3_600);
    r.speak(1);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 70, 8],
    ]);
  });

  it("is right for each of two gaps before the room is heard", async () => {
    const r = await room();
    r.speak(10);
    r.pause();
    r.sleep(40);
    r.resume();
    r.sleep(20);
    r.speak(2);
    r.sleep(2);
    r.speak(2);
    await r.settle();
    // On disk, but not finished with a guess.
    expect(r.files()).toEqual([
      [0, 0, "open"],
      [1, 70, "open"],
      [2, 74, "open"],
    ]);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 30, 2],
      [2, 34, 7],
    ]);
  });

  it("is right when the room is first heard after more than a minute", async () => {
    const r = await room();
    r.speak(10);
    r.pause();
    r.sleep(40);
    r.resume();
    r.sleep(20);
    r.speak(62);
    await r.hear();
    r.speak(5);
    r.stop();
    await r.hear();
    expect(r.files()).toEqual([
      [0, 0, 10],
      [1, 30, 67],
    ]);
  });
});
