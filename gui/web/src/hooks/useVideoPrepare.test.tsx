import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelVideoPrepare,
  fetchVideoPrepare,
  startVideoPrepare,
} from "../api";
import { videoPrepareRow } from "../test/videoMonitorFixtures";
import { useVideoPrepare } from "./useVideoPrepare";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: vi.fn(),
  fetchVideoPrepare: vi.fn(),
  startVideoPrepare: vi.fn(),
}));

const start = vi.mocked(startVideoPrepare);
const poll = vi.mocked(fetchVideoPrepare);
const cancel = vi.mocked(cancelVideoPrepare);
const building = (done: number) =>
  videoPrepareRow({ state: "building", done, total: 12 });
const ready = videoPrepareRow({ state: "ready", done: 12, total: 12 });

function renderPrepare(initial = { projectPath: "/ep", mediaKey: "a" }) {
  const target = { sec: 5 };
  const onProgress = vi.fn(async () => undefined);
  const view = renderHook(
    (props: {
      projectPath: string;
      mediaKey: string;
      enabled?: boolean;
      fullHd?: boolean;
    }) =>
      useVideoPrepare({
        enabled: props.enabled ?? true,
        projectPath: props.projectPath,
        mediaKey: props.mediaKey,
        fullHd: props.fullHd,
        getTargetSec: () => target.sec,
        onProgress,
      }),
    {
      initialProps: initial as typeof initial & {
        enabled?: boolean;
        fullHd?: boolean;
      },
    },
  );
  return { ...view, target, onProgress };
}

const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

describe("useVideoPrepare", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.resetAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("tells the host at once when the 1080p files are switched on or off", async () => {
    start.mockResolvedValue([ready]);
    const { rerender } = renderPrepare();
    await advance(0);
    for (const fullHd of [true, false]) {
      rerender({ projectPath: "/ep", mediaKey: "a", fullHd });
      await advance(0);
      expect(start).toHaveBeenLastCalledWith(
        "/ep",
        { playheadSec: 5, retry: false, fullHd },
        expect.any(AbortSignal),
      );
    }
    expect(start).toHaveBeenCalledTimes(3);
  });

  it("asks for, and cancels, a count with the 1080p files where they play", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockResolvedValue([building(4)]);
    cancel.mockResolvedValue([ready]);
    const { result, rerender } = renderPrepare();
    rerender({ projectPath: "/ep", mediaKey: "a", fullHd: true });
    await advance(1000);
    expect(poll).toHaveBeenLastCalledWith("/ep", expect.any(AbortSignal), {
      fullHd: true,
    });
    await act(async () => result.current.cancel());
    expect(cancel).toHaveBeenLastCalledWith("/ep", expect.any(AbortSignal), {
      fullHd: true,
    });
  });

  it("follows a build with slower and slower polls, and stops asking when it is ready", async () => {
    start.mockResolvedValue([building(3)]);
    poll
      .mockResolvedValueOnce([building(6)])
      .mockResolvedValueOnce([building(9)])
      .mockResolvedValueOnce([ready]);
    const { result, onProgress } = renderPrepare();
    await advance(0);
    expect(result.current.cameras).toEqual([building(3)]);
    await advance(1000);
    expect(poll).toHaveBeenCalledTimes(1);
    await advance(1999);
    expect(poll).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(poll).toHaveBeenCalledTimes(2);
    await advance(4000);
    expect(result.current.cameras).toEqual([ready]);
    await advance(60_000);
    expect(poll).toHaveBeenCalledTimes(3);
    expect(start).toHaveBeenCalledTimes(1);
    expect(onProgress).toHaveBeenCalledTimes(4);
  });

  it("tells the host when the playhead has moved far, and only then", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockResolvedValue([building(4)]);
    const { target } = renderPrepare();
    await advance(0);
    target.sec = 14.9;
    await advance(1000);
    expect(start).toHaveBeenCalledTimes(1);
    target.sec = 15;
    await advance(2000);
    expect(start).toHaveBeenLastCalledWith(
      "/ep",
      { playheadSec: 15 },
      expect.any(AbortSignal),
    );
    await advance(4000);
    expect(start).toHaveBeenCalledTimes(2);
  });

  it("says once a minute where its playhead is during a long build", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockResolvedValue([building(4)]);
    renderPrepare();
    await advance(59_000);
    expect(start).toHaveBeenCalledTimes(1);
    await advance(120_000);
    expect(start).toHaveBeenCalledTimes(3);
  });

  it.each(["video_cache_full", "video_disk_low"])(
    "has the host go on where the playhead goes when it ran out of room (%s)",
    async (error_code) => {
      const kept = videoPrepareRow({
        state: "failed",
        done: 6,
        total: 12,
        error_code,
      });
      start.mockResolvedValue([kept]);
      const { result, target } = renderPrepare();
      await advance(30_000);
      target.sec = 14;
      await advance(29_000);
      expect(start).toHaveBeenCalledTimes(1);
      start.mockResolvedValue([building(6)]);
      poll.mockResolvedValueOnce([building(7)]).mockResolvedValue([kept]);
      target.sec = 900;
      await advance(1000);
      expect(start).toHaveBeenLastCalledWith(
        "/ep",
        { playheadSec: 900 },
        expect.any(AbortSignal),
      );
      expect(result.current.cameras).toEqual([building(6)]);
      await advance(50_000);
      expect(result.current.cameras).toEqual([kept]);
      // Nothing is asked while nothing moves.
      expect(poll).toHaveBeenCalledTimes(2);
      expect(start).toHaveBeenCalledTimes(2);
      // But once a minute it says that this screen is still there, while it can be seen.
      start.mockResolvedValue([kept]);
      const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
      await advance(120_000);
      expect(start).toHaveBeenCalledTimes(2);
      hidden.mockRestore();
      await advance(1000);
      expect(start).toHaveBeenCalledTimes(3);
      await advance(61_000);
      expect(start).toHaveBeenCalledTimes(4);
    },
  );

  it("keeps the last progress through a dropped poll and a manifest that will not load", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockRejectedValueOnce(new Error("offline")).mockResolvedValue([ready]);
    const { result, onProgress } = renderPrepare();
    onProgress.mockRejectedValueOnce(new Error("no manifest"));
    await advance(1000);
    expect(result.current.cameras).toEqual([building(3)]);
    expect(result.current.error).toBeNull();
    await advance(2000);
    expect(result.current.cameras).toEqual([ready]);
  });

  it("reports a request the host refused, and asks again with retry", async () => {
    start.mockRejectedValueOnce(new Error("The host is busy."));
    start.mockResolvedValueOnce([ready]);
    const { result } = renderPrepare();
    await advance(0);
    expect(result.current.error).toBe("The host is busy.");
    act(() => result.current.retry());
    await advance(0);
    expect(start).toHaveBeenLastCalledWith(
      "/ep",
      { playheadSec: 5, retry: true },
      expect.any(AbortSignal),
    );
    expect(result.current.error).toBeNull();
    expect(result.current.cameras).toEqual([ready]);
  });

  it("sends one cancel per press, shows it at once, and leaves Cancel usable if it fails", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockResolvedValue([building(3)]);
    const stopped = videoPrepareRow({ state: "cancelled", total: 12 });
    cancel.mockRejectedValueOnce(new Error("offline"));
    cancel.mockResolvedValueOnce([stopped]);
    const { result } = renderPrepare();
    await advance(0);
    act(() => {
      result.current.cancel();
      result.current.cancel();
    });
    await advance(0);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(result.current.cameras).toEqual([building(3)]);
    act(() => result.current.cancel());
    await advance(0);
    expect(result.current.cameras).toEqual([stopped]);
  });

  it("ignores progress that is older than a cancel", async () => {
    const stopped = videoPrepareRow({ state: "cancelled", total: 12 });
    let answerPoll!: (rows: (typeof stopped)[]) => void;
    start.mockResolvedValue([building(3)]);
    poll.mockReturnValueOnce(
      new Promise((resolve) => {
        answerPoll = resolve;
      }),
    );
    poll.mockRejectedValueOnce(new Error("offline"));
    poll.mockResolvedValue([stopped]);
    cancel.mockResolvedValue([stopped]);
    const { result } = renderPrepare();
    await advance(1000);
    act(() => result.current.cancel());
    await advance(0);
    answerPoll([building(4)]);
    await advance(0);
    expect(result.current.cameras).toEqual([stopped]);
    await advance(2000);
    expect(result.current.cameras).toEqual([stopped]);
    await advance(60_000);
    expect(poll).toHaveBeenCalledTimes(3);
  });

  it("retries once per press, not each time the surface opens again", async () => {
    start.mockResolvedValue([ready]);
    const { result, rerender } = renderPrepare();
    await advance(0);
    act(() => result.current.retry());
    await advance(0);
    for (const enabled of [false, true]) {
      rerender({ projectPath: "/ep", mediaKey: "a", enabled });
      await advance(0);
    }
    expect(start.mock.calls.map(([, body]) => body.retry)).toEqual([
      false,
      true,
      false,
    ]);
  });

  it("stops asking when closed, and starts over for another project without retrying it", async () => {
    start.mockResolvedValue([building(3)]);
    poll.mockResolvedValue([building(3)]);
    const { result, rerender, unmount } = renderPrepare();
    await advance(0);
    act(() => result.current.retry());
    await advance(0);
    rerender({ projectPath: "/other", mediaKey: "a" });
    expect(result.current.cameras).toEqual([]);
    await advance(0);
    expect(start).toHaveBeenLastCalledWith(
      "/other",
      { playheadSec: 5, retry: false },
      expect.any(AbortSignal),
    );
    rerender({ projectPath: "/other", mediaKey: "a", enabled: false });
    const asked = poll.mock.calls.length;
    await advance(20_000);
    expect(poll).toHaveBeenCalledTimes(asked);
    expect(result.current.cameras).toEqual([]);
    unmount();
  });
});
