import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoStill } from "../api";
import { useDawStore } from "../state/dawStore";
import { videoStill } from "../test/videoMonitorFixtures";
import {
  MAX_STILL_TILES,
  STILL_SETTLE_MS,
  usePausedStills,
} from "./usePausedStills";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoStill: vi.fn(),
}));

const asked = () =>
  vi.mocked(fetchVideoStill).mock.calls.map(([, fp, sec]) => [fp, sec]);
const moveTo = (playheadSec: number) =>
  act(() => {
    useDawStore.setState({ playheadSec });
  });
const settle = (ms = STILL_SETTLE_MS) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

type Props = {
  readonly enabled: boolean;
  readonly fps: readonly string[];
  readonly reloadKey?: number;
};

function mount(fps: readonly string[] = ["fp-lead", "fp-side"]) {
  const onStill = vi.fn();
  const view = renderHook(
    (props: { enabled: boolean; fps: readonly string[]; reloadKey?: number }) =>
      usePausedStills({
        enabled: props.enabled,
        projectPath: "/ep",
        reloadKey: props.reloadKey ?? 0,
        readFiles: () =>
          props.fps.map((quickFp) => ({
            quickFp,
            sec: useDawStore.getState().playheadSec,
            rate: 1,
          })),
        onStill,
      }),
    { initialProps: { enabled: true, fps } as Props },
  );
  return { ...view, onStill };
}

describe("usePausedStills", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useDawStore.setState({ playheadSec: 4, isPlaying: false });
    vi.mocked(fetchVideoStill).mockImplementation(async (_path, quick_fp) =>
      videoStill({ quick_fp }),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
    useDawStore.setState({ playheadSec: 0 });
  });

  it("asks once the playhead rests, the lead camera first", async () => {
    const { onStill } = mount();
    await settle(STILL_SETTLE_MS - 10);
    moveTo(5);
    await settle(STILL_SETTLE_MS - 10);
    expect(asked()).toEqual([]);
    await settle(10);
    expect(asked()).toEqual([
      ["fp-lead", 5],
      ["fp-side", 5],
    ]);
    expect(vi.mocked(fetchVideoStill).mock.calls[0]?.[3]).toMatchObject({
      keep: false,
    });
    expect(onStill.mock.calls).toEqual([
      ["fp-lead", videoStill({ quick_fp: "fp-lead" })],
      ["fp-side", videoStill({ quick_fp: "fp-side" })],
    ]);
  });

  it("asks nothing again until the moment or the cameras change", async () => {
    const { rerender } = mount();
    await settle();
    rerender({ enabled: true, fps: ["fp-lead", "fp-side"] });
    act(() => useDawStore.setState({ isPlaying: false }));
    await settle();
    expect(asked()).toHaveLength(2);
    rerender({ enabled: true, fps: ["fp-other"] });
    await settle();
    expect(asked().slice(2)).toEqual([["fp-other", 4]]);
  });

  it("drops the answer and the rest of the cameras when the playhead moves on", async () => {
    let answer = (_still: ReturnType<typeof videoStill>) => {};
    vi.mocked(fetchVideoStill).mockImplementationOnce(
      () => new Promise((resolve) => (answer = resolve)),
    );
    const { onStill } = mount();
    await settle();
    moveTo(9);
    const signal = vi.mocked(fetchVideoStill).mock.calls[0]?.[3]?.signal;
    expect(signal?.aborted).toBe(true);
    await act(async () => answer(videoStill()));
    expect(onStill).not.toHaveBeenCalled();
    expect(asked()).toEqual([["fp-lead", 4]]);
    await settle();
    expect(asked().slice(1)).toEqual([
      ["fp-lead", 9],
      ["fp-side", 9],
    ]);
  });

  it("goes on to the next camera when the host has no frame of one", async () => {
    vi.mocked(fetchVideoStill).mockRejectedValueOnce(new Error("offline"));
    const { onStill, rerender } = mount();
    await settle();
    expect(onStill.mock.calls.map(([fp]) => fp)).toEqual(["fp-side"]);
    // Refresh tries again.
    rerender({ enabled: true, fps: ["fp-lead"], reloadKey: 1 });
    await settle();
    expect(onStill.mock.calls.map(([fp]) => fp)).toEqual([
      "fp-side",
      "fp-lead",
    ]);
  });

  it("asks nothing while disabled, after leaving, or for a big grid", async () => {
    const big = Array.from(
      { length: MAX_STILL_TILES + 1 },
      (_, i) => `fp-${i}`,
    );
    const { rerender, unmount } = mount(big);
    await settle();
    rerender({ enabled: false, fps: ["fp-lead"] });
    await settle();
    rerender({ enabled: true, fps: ["fp-lead"] });
    unmount();
    await settle();
    expect(asked()).toEqual([]);
  });
});
