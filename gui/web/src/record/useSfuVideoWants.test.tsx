import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SPEAKER_SWAP_HOLD_MS } from "./keeper/sfuReceivePolicy";
import {
  getLiveVideoWants,
  resetLiveVideoBridge,
  subscribeLiveVideoWants,
} from "./monitor/liveVideoBridge";
import { type SfuCameraTile, useSfuVideoWants } from "./useSfuVideoWants";

const tiles = (speaker?: string): SfuCameraTile[] =>
  ["a", "b", "c", "d", "e", "f"].map((id) => ({
    id,
    speaking: id === speaker,
  }));

const shownOf = (): string[] =>
  [...(getLiveVideoWants() ?? new Map())]
    .filter(([, want]) => want !== "off")
    .map(([id]) => id);

describe("useSfuVideoWants (#6557)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    resetLiveVideoBridge();
  });

  it("a computer takes every camera", () => {
    const { result } = renderHook(() =>
      useSfuVideoWants({ enabled: true, phone: false, tiles: tiles() }),
    );
    expect(result.current.shown).toBeNull();
    expect(shownOf()).toEqual(["a", "b", "c", "d", "e", "f"]);
  });

  it("a phone swaps in a new speaker once the cameras showing have had their moment", () => {
    const { rerender } = renderHook(
      ({ speaker }: { speaker?: string }) =>
        useSfuVideoWants({ enabled: true, phone: true, tiles: tiles(speaker) }),
      { initialProps: {} },
    );
    expect(shownOf()).toEqual(["a", "b", "c", "d"]);
    // Speaking a second in: held back, then swapped when the hold runs out.
    act(() => {
      vi.advanceTimersByTime(1_000);
    });
    rerender({ speaker: "f" });
    expect(shownOf()).toEqual(["a", "b", "c", "d"]);
    act(() => {
      vi.advanceTimersByTime(SPEAKER_SWAP_HOLD_MS);
    });
    // Nobody shown has spoken: the last of them in the grid makes room.
    expect(shownOf()).toEqual(["a", "b", "c", "f"]);
  });

  it("a phone never turns every camera off on the way in, nor takes them all on the way out", () => {
    const published: Array<Record<string, string> | null> = [];
    const stop = subscribeLiveVideoWants(() => {
      const wants = getLiveVideoWants();
      published.push(wants && Object.fromEntries(wants));
    });
    const props = { enabled: true, phone: true, tiles: tiles() };
    const four = { a: "full", b: "full", c: "full", d: "full" };
    const first = renderHook(() => useSfuVideoWants(props));
    expect(published).toEqual([{ ...four, e: "off", f: "off" }]);
    first.unmount();
    expect(published.at(-1)).toEqual({}); // nothing shows a camera now
    renderHook(() => useSfuVideoWants(props));
    expect(published.slice(1)).toEqual([{}, { ...four, e: "off", f: "off" }]);
    stop();
  });

  it("small tiles take the small picture, measured from the grid", () => {
    let width = 400;
    let resized = (): void => undefined;
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          resized = cb;
        }
        observe() {}
        disconnect() {}
      },
    );
    const grid = document.createElement("div");
    const tile = document.createElement("article");
    tile.className = "record-live-tile";
    tile.getBoundingClientRect = () => ({ width }) as DOMRect;
    grid.append(tile);
    const { result } = renderHook(() =>
      useSfuVideoWants({ enabled: true, phone: false, tiles: tiles() }),
    );
    act(() => result.current.gridRef(grid));
    expect(getLiveVideoWants()?.get("a")).toBe("full");
    width = 190;
    act(() => resized());
    expect(getLiveVideoWants()?.get("a")).toBe("small");
    vi.unstubAllGlobals();
  });

  it("a room without a media server leaves the choice to the mesh", () => {
    renderHook(() =>
      useSfuVideoWants({ enabled: false, phone: true, tiles: tiles() }),
    );
    expect(getLiveVideoWants()).toBeNull();
  });

  it("takes no camera once the panel goes, since nothing shows one", () => {
    const { unmount } = renderHook(() =>
      useSfuVideoWants({ enabled: true, phone: false, tiles: tiles() }),
    );
    expect(getLiveVideoWants()?.size).toBe(6);
    unmount();
    expect(getLiveVideoWants()).toEqual(new Map());
  });
});
