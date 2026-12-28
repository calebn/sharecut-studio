import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { seedKeeper } from "../test/inbox/keeperRig";
import { ApiError } from "../utils/apiError";
import { MemorySink } from "./keeper/store";
import type { RecordSnapshot } from "./types";
import type { RemovedSendResult, RemovedSendWatch } from "./upload/removedSend";
import {
  removedSendAtRisk,
  useLastSeenTake,
  useRemovedSend,
} from "./useRemovedSend";

const { pass } = vi.hoisted(() => ({
  pass: vi.fn<
    (args: { watch: RemovedSendWatch }) => Promise<RemovedSendResult>
  >(),
}));
vi.mock("./upload/removedSend", () => ({ sendRemovedRecording: pass }));

const found = { sessionId: "s1", lastTakeIndex: 0 };
const videoHeld = new Set<string>();
const saved = { kind: "saved", videoCutShort: false, videoHeld } as const;
const unsent = {
  kind: "unsent",
  videoUnsent: false,
  videoHeld,
  audio: true,
} as const;
const pending = { kind: "pending" } as const;
const args = {
  removedByHost: false,
  token: "tok",
  seat: { participantId: "p_g", lease: "saved" },
  settled: true,
  sink: new MemorySink(),
};

const turn = (ms = 0) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

describe("useRemovedSend", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    pass.mockReset();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("waits for a removed seat and settled capture", async () => {
    renderHook(() => useRemovedSend({ ...args, seat: null }));
    renderHook(() => useRemovedSend({ ...args, settled: false }));
    await turn();
    expect(pass).not.toHaveBeenCalled();
  });

  it("retries a dropped send by itself and ends on saved", async () => {
    pass
      .mockImplementationOnce(async ({ watch }) => {
        watch.onFiles({ ...found, hasVideo: true, hasAudio: false });
        throw new TypeError("offline");
      })
      .mockImplementationOnce(async () => pending)
      .mockImplementationOnce(async () => saved);
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    expect(result.current.phase).toEqual({
      kind: "unsent",
      videoUnsent: true,
      videoHeld,
      audio: false,
    });
    expect(result.current.found).toEqual(found);
    await turn(4_000);
    await turn(1_500);
    expect(result.current.phase).toEqual(saved);
    await turn(60_000);
    expect(pass).toHaveBeenCalledTimes(3);
  });

  it("still asks about video found by an earlier or a later look", async () => {
    let lateLook: RemovedSendWatch["onFiles"] = () => undefined;
    pass
      .mockImplementationOnce(async ({ watch }) => {
        watch.onFiles({ ...found, hasVideo: false, hasAudio: true });
        lateLook = watch.onFiles;
        throw new TypeError("offline");
      })
      .mockImplementationOnce(async ({ watch }) => {
        watch.onFiles({ ...found, hasVideo: false, hasAudio: true });
        throw new TypeError("offline");
      });
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    expect(result.current.phase).toMatchObject({ videoUnsent: false });

    act(() => lateLook({ ...found, hasVideo: true, hasAudio: true }));
    expect(result.current.phase).toMatchObject({ videoUnsent: true });

    await turn(4_000);
    expect(result.current.phase).toMatchObject({ videoUnsent: true });
  });

  it("stays as before when the video is found after the grant ended", async () => {
    let lateLook: RemovedSendWatch["onFiles"] = () => undefined;
    pass.mockImplementation(async ({ watch }) => {
      lateLook = watch.onFiles;
      throw new ApiError("gone", "invalid_lease", 403);
    });
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();

    act(() => lateLook({ ...found, hasVideo: true, hasAudio: true }));

    expect(result.current.phase).toEqual({ kind: "none" });
  });

  it("shows the ended page as before once the grant is over", async () => {
    pass.mockImplementation(async ({ watch }) => {
      watch.onFiles({ ...found, hasVideo: false, hasAudio: true });
      throw new ApiError("gone", "invalid_lease", 403);
    });
    const { result } = renderHook(() => useRemovedSend(args));
    await turn(60_000);
    expect(result.current.phase).toEqual({ kind: "none" });
    expect(pass).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["the grant is over and the host removed them", "invalid_lease", true],
    ["the host refused them", "record_removed_refused", false],
  ])("closes with this device's take once %s", async (_how, code, told) => {
    pass.mockRejectedValue(new ApiError("gone", code, 403));
    const sink = new MemorySink();
    await seedKeeper(sink, {
      sessionId: "s1",
      participantId: "p_g",
      takeIndex: 2,
    });
    const { result } = renderHook(() =>
      useRemovedSend({ ...args, sink, removedByHost: told }),
    );
    await turn(60_000);
    expect(result.current.phase).toEqual({
      kind: "closed",
      refused: !told,
      takes: { sessionId: "s1", lastTakeIndex: 2 },
      audio: true,
      unreadable: false,
    });
    expect(result.current.found).toBeNull();
    expect(pass).toHaveBeenCalledTimes(1);
  });

  it("says a dropped send found audio only when it did", async () => {
    pass.mockImplementationOnce(async ({ watch }) => {
      watch.onFiles({ ...found, hasVideo: false, hasAudio: true });
      watch.onFiles({ ...found, hasVideo: true, hasAudio: true });
      throw new TypeError("offline");
    });
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    expect(result.current.phase).toMatchObject({
      kind: "unsent",
      videoUnsent: true,
      audio: true,
    });
  });

  it.each([
    [
      "a dropped pass",
      async ({ watch }: { watch: RemovedSendWatch }) => {
        watch.onFiles({ ...found, hasVideo: true, hasAudio: true });
        throw new TypeError("offline");
      },
    ],
    [
      "an unsent result",
      async () => ({ ...unsent, videoUnsent: true, audio: true }),
    ],
  ])(
    "keeps what %s found when Try saving again fails before it looks",
    async (_how, first) => {
      pass
        .mockImplementationOnce(first)
        .mockRejectedValue(new TypeError("offline"));
      const { result } = renderHook(() => useRemovedSend(args));
      await turn();
      await act(async () => {
        result.current.retry();
      });
      await turn();
      expect(pass).toHaveBeenCalledTimes(2);
      expect(result.current.phase).toMatchObject({
        kind: "unsent",
        videoUnsent: true,
        audio: true,
      });
      expect(removedSendAtRisk(result.current.phase, false)).toBe(true);
    },
  );

  it("takes a finished pass's word that the video all went", async () => {
    pass
      .mockImplementationOnce(async ({ watch }) => {
        watch.onFiles({ ...found, hasVideo: true, hasAudio: true });
        return unsent;
      })
      .mockRejectedValue(new TypeError("offline"));
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    await act(async () => {
      result.current.retry();
    });
    await turn();
    expect(pass).toHaveBeenCalledTimes(2);
    expect(result.current.phase).toMatchObject({
      kind: "unsent",
      videoUnsent: false,
      audio: true,
    });
  });

  it.each([
    ["link", { token: "other" }],
    ["person", { seat: { participantId: "p_h", lease: "saved" } }],
  ])("forgets what was found when the %s changes", async (_what, next) => {
    pass
      .mockImplementationOnce(async ({ watch }) => {
        watch.onFiles({ ...found, hasVideo: true, hasAudio: true });
        throw new TypeError("offline");
      })
      .mockRejectedValue(new TypeError("offline"));
    const { result, rerender } = renderHook(
      (props: typeof args) => useRemovedSend(props),
      { initialProps: args },
    );
    await turn();
    expect(result.current.phase).toMatchObject({ audio: true });
    rerender({ ...args, ...next });
    await turn();
    await act(async () => {
      result.current.retry();
    });
    await turn();
    expect(result.current.phase).toMatchObject({
      kind: "unsent",
      videoUnsent: false,
      audio: false,
    });
  });

  it("closes saying this device's storage could not be read", async () => {
    pass.mockRejectedValue(new ApiError("gone", "invalid_lease", 403));
    const sink = new MemorySink();
    sink.entries = async function* () {
      yield* [];
      throw new DOMException("no", "SecurityError");
    };
    const { result } = renderHook(() =>
      useRemovedSend({ ...args, sink, removedByHost: true }),
    );
    await turn(60_000);
    expect(result.current.phase).toEqual({
      kind: "closed",
      refused: false,
      takes: null,
      audio: false,
      unreadable: true,
    });
  });

  it("stays saved when the network flaps afterwards", async () => {
    pass.mockResolvedValueOnce(saved).mockRejectedValue(new TypeError("x"));
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    window.dispatchEvent(new Event("online"));
    await turn(10_000);
    expect(result.current.phase).toEqual(saved);
    expect(pass).toHaveBeenCalledTimes(1);
  });

  it("sends again when asked", async () => {
    pass.mockResolvedValueOnce(unsent).mockResolvedValue(saved);
    const { result } = renderHook(() => useRemovedSend(args));
    await turn();
    expect(result.current.phase).toEqual(unsent);
    await act(async () => {
      result.current.retry();
    });
    await turn();
    expect(result.current.phase).toEqual(saved);
  });
});

describe("removedSendAtRisk", () => {
  it.each([
    ["while sending", { kind: "sending", percent: 1 }, false, true],
    ["with nothing to send", { kind: "none" }, false, false],
    ["once saved", saved, false, false],
    ["with audio unsent", unsent, false, true],
    ["once a copy of the audio is saved", unsent, true, false],
    ["with video unsent", { ...unsent, videoUnsent: true }, true, true],
    [
      "with only video left, sent",
      { ...unsent, audio: false, videoUnsent: false },
      false,
      false,
    ],
  ] as const)("%s", (_name, phase, copied, atRisk) => {
    expect(removedSendAtRisk(phase, copied)).toBe(atRisk);
  });
});

describe("useLastSeenTake", () => {
  it("keeps the take after a removal clears the snapshot", () => {
    const snapshot = { session_id: "s1", take_index: 1 } as RecordSnapshot;
    const { result, rerender } = renderHook(
      (current: RecordSnapshot | null) => useLastSeenTake(current),
      { initialProps: null as RecordSnapshot | null },
    );
    expect(result.current).toBeNull();
    rerender(snapshot);
    rerender(null);
    expect(result.current).toEqual({ sessionId: "s1", lastTakeIndex: 1 });
  });
});
