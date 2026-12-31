import { act, render } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import {
  CLIP_FILL,
  readyEntry as ready,
  restoreWaveformLayerDom,
  stubWaveformLayerDom,
  WAVEFORM_LAYER_PROPS,
} from "../test/waveform";
import type { BitmapEntry } from "../waveform/bitmapCache";
import { bitmapCache } from "../waveform/bitmapCache";
import {
  recordLongTaskForTests,
  setHardwareEnvironmentForTests,
} from "../waveform/qualityTier";
import type { RasterRequest } from "../waveform/rasterClient";
import type { StatusEntry } from "../waveform/types";

const state = vi.hoisted(() => ({
  entries: {} as Record<string, unknown>,
  loaded: new Set<number>(),
  pcm: false,
  rasters: [] as unknown[],
  tileRequests: [] as {
    ref: string;
    level: number;
    tiles: number[];
    priority: number;
  }[],
  tileRequestCalls: 0,
  pcmRequests: [] as number[][],
  pcmRequestCalls: 0,
  listeners: new Set<() => void>(),
  done: new Set<(key: string, entry?: BitmapEntry) => void>(),
  dropped: new Set<(key: string) => void>(),
  failed: new Set<(key: string) => void>(),
}));

/** Set a status entry the way a poll would, notifying subscribers. */
function setEntry(ref: string, entry: unknown) {
  act(() => {
    state.entries[ref] = entry;
    for (const fn of state.listeners) {
      fn();
    }
  });
}

vi.mock("../waveform/statusStore", async () => {
  const { useSyncExternalStore } = await import("react");
  return {
    useWaveformStatus: (_p: string, _k: string, ref: string) =>
      useSyncExternalStore(
        (fn: () => void) => {
          state.listeners.add(fn);
          return () => state.listeners.delete(fn);
        },
        () => state.entries[ref] ?? null,
      ),
  };
});
vi.mock("../waveform/pyramidStore", () => ({
  PRIORITY_VISIBLE: 0,
  PRIORITY_OVERSCAN: 1,
  replaceTileRequests: (
    _owner: string,
    requests: {
      source: { ref: string };
      level: number;
      tiles: number[];
      priority: number;
    }[],
  ) => {
    state.tileRequestCalls += 1;
    state.tileRequests = requests.map((r) => ({
      ref: r.source.ref,
      level: r.level,
      tiles: [...r.tiles],
      priority: r.priority,
    }));
  },
  hasBins: (_m: unknown, level: number) => state.loaded.has(level),
  getBins: (_m: unknown, _l: number, _b: number, count: number) =>
    new Int16Array(count * 3).fill(1000),
  subscribePyramid: () => () => {},
}));
vi.mock("../waveform/pcmStore", () => ({
  replacePcmRequests: (
    _owner: string,
    requests: { b0: number; b1: number }[],
  ) => {
    state.pcmRequestCalls += 1;
    state.pcmRequests = requests.map((r) => [r.b0, r.b1]);
  },
  getPcm: (_k: string, frameStart: number) =>
    state.pcm
      ? { pcm: new Int16Array(8), pcmStart: Math.floor(frameStart) }
      : null,
  subscribePcm: () => () => {},
}));
vi.mock("../waveform/rasterClient", () => ({
  requestRaster: (req: unknown) => state.rasters.push(req),
  subscribeRasterDone: (fn: (key: string, entry?: BitmapEntry) => void) => {
    state.done.add(fn);
    return () => state.done.delete(fn);
  },
  subscribeRasterDropped: (fn: (key: string) => void) => {
    state.dropped.add(fn);
    return () => state.dropped.delete(fn);
  },
  subscribeRasterFailed: (fn: (key: string) => void) => {
    state.failed.add(fn);
    return () => state.failed.delete(fn);
  },
  hasRaster: (key: string, provisional: boolean) =>
    (state.rasters as { key: string; provisional: boolean }[]).some(
      (r) => r.key === key && r.provisional === provisional,
    ),
}));
const quiet = vi.hoisted(() => ({ calls: 0 }));
vi.mock("./quietWash", async (importOriginal) => {
  const mod = await importOriginal<typeof import("./quietWash")>();
  return {
    ...mod,
    pyramidColumnPeaks: (
      ...args: Parameters<typeof mod.pyramidColumnPeaks>
    ) => {
      quiet.calls += 1;
      return mod.pyramidColumnPeaks(...args);
    },
  };
});

const { WaveformLayer } = await import("./WaveformLayer");

const drawImage = vi.fn();
const baseProps: typeof WAVEFORM_LAYER_PROPS & {
  minWidthCss?: number;
  clipGainDb?: number;
} = WAVEFORM_LAYER_PROPS;

function mount(props: Partial<typeof baseProps> = {}) {
  const onRender = vi.fn();
  const tree = (p: Partial<typeof baseProps>) => (
    <div className="clip-block" style={{ background: CLIP_FILL }}>
      <Profiler id="layer" onRender={onRender}>
        <WaveformLayer {...baseProps} {...p} />
      </Profiler>
    </div>
  );
  const view = render(tree(props));
  const update = (p: Partial<typeof baseProps>) => view.rerender(tree(p));
  const tiles = () => [
    ...view.container.querySelectorAll<HTMLCanvasElement>(
      "canvas.clip-waveform-tile",
    ),
  ];
  return { ...view, tiles, onRender, update };
}

const rasters = () => state.rasters as RasterRequest[];

describe("WaveformLayer", () => {
  let dom: ReturnType<typeof stubWaveformLayerDom>;

  beforeEach(() => {
    state.entries = { "track:host": ready() };
    state.loaded = new Set([0, 1, 2, 3, 4, 5]);
    state.pcm = false;
    state.rasters = [];
    state.tileRequests = [];
    state.tileRequestCalls = 0;
    state.pcmRequests = [];
    state.pcmRequestCalls = 0;
    dom = stubWaveformLayerDom(drawImage);
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      scrollLeft: 0,
      timelineViewportWidth: 800,
      waveformAmpZoom: 1,
      waveformScale: "auto",
      waveformPostFader: false,
    });
  });

  afterEach(() => {
    bitmapCache.clear();
    restoreWaveformLayerDom();
  });

  it("draws nothing under the minimum clip width", () => {
    const { container } = mount({ clipWidthCss: 5 });
    expect(container.querySelector(".clip-waveform")).toBeNull();
  });

  it("draws nothing under MIN_CLIP_CSS_PX unless a narrower minWidthCss is given", () => {
    const narrow = mount({ clipWidthCss: 3 });
    expect(narrow.container.querySelector(".clip-waveform")).toBeNull();
    narrow.unmount();
    const joined = mount({ clipWidthCss: 3, minWidthCss: 1 });
    expect(joined.tiles()).toHaveLength(1);
    expect(joined.tiles()[0]!.style.width).toBe("3px");
    joined.update({ clipWidthCss: 0.5, minWidthCss: 1 });
    expect(joined.container.querySelector(".clip-waveform")).toBeNull();
  });

  it("mounts the visible tiles (plus overscan) and rasterizes them from bins", () => {
    const { tiles } = mount();
    // View 0..800 plus 512 overscan: tiles 0..2 (1536 px).
    expect(tiles().map((c) => c.style.left)).toEqual([
      "0px",
      "512px",
      "1024px",
    ]);
    expect(tiles()[0]!.width).toBe(512);
    expect(tiles()[0]!.height).toBe(50);
    const first = rasters()[0]!;
    // 100 px/s at dpr 1: 480 frames per column, level 1 (256) draws it.
    expect(first.job).toMatchObject({
      cols: 512,
      rows: 50,
      mode: "pyramid",
      frameStart: 0,
      sppDev: 480,
      ampZoom: 1,
    });
    expect(first.job.source).toMatchObject({ kind: "pyramid", spp: 256 });
    expect(first.provisional).toBe(false);
    expect(first.wanted()).toBe(true);
    expect(rasters().map((r) => [r.tile, r.priority])).toEqual([
      [0, 0],
      [1, 0],
      [2, 1],
    ]);
    expect(state.tileRequests[0]).toMatchObject({ level: 1, tiles: [0] });
  });

  it("sizes the first tiles before the resize observer fires", () => {
    stubResizeObserver();
    const { tiles } = mount();
    expect(tiles()[0]?.height).toBe(50);
  });

  it("follows the layer height when its observer reports a resize (a lane-height step)", () => {
    const { container, tiles } = mount();
    expect(tiles()[0]!.height).toBe(50);
    const layer = container.querySelector(".clip-waveform") as Element;
    const watching = () =>
      FakeResizeObserver.all.filter((o) => o.targets.includes(layer));
    expect(watching()).toHaveLength(1);

    dom.setClientHeight(90);
    act(() => watching()[0]!.fire());
    // devicePixelRatio is stubbed to 1, so the backing store is round(90 * 1).
    expect(tiles()[0]!.height).toBe(90);
    expect(watching()).toHaveLength(1);
  });

  it("draws a cached bitmap instead of rasterizing again", () => {
    mount();
    const req = rasters()[0]!;
    bitmapCache.set(req.key, {
      bitmap: { close: vi.fn() } as unknown as ImageBitmap,
      width: 512,
      height: 50,
      group: req.group,
      zoom: req.zoom,
      tile: req.tile,
      provisional: false,
    });
    state.rasters = [];
    const again = mount();
    expect(drawImage).toHaveBeenCalled();
    expect(rasters().map((r) => r.tile)).not.toContain(0);
    again.unmount();
  });

  it("renders a provisional tile from a coarser level while bins load", () => {
    state.loaded = new Set([3]);
    mount();
    const first = rasters()[0]!;
    expect(first.provisional).toBe(true);
    expect(first.job.source).toMatchObject({ kind: "pyramid", spp: 4096 });
  });

  it("switches to host PCM below level 0, never for guests", () => {
    // 1000 px/s: 48 frames per column.
    mount({ zoom: 1000 });
    expect(state.pcmRequests[0]).toEqual([0, 0]);
    state.pcm = true;
    state.rasters = [];
    mount({ zoom: 1000 });
    expect(rasters()[0]!.job.mode).toBe("pcm");
    state.rasters = [];
    state.pcmRequests = [];
    useDawStore.setState({ projectPath: "share:tok" });
    mount({ zoom: 1000 });
    expect(state.pcmRequests).toEqual([]);
    expect(rasters()[0]!.job.mode).toBe("pyramid");
  });

  it("re-renders on scroll only when its tile range changes", () => {
    const { onRender, tiles } = mount();
    onRender.mockClear();
    act(() => useDawStore.setState({ scrollLeft: 100 }));
    act(() => useDawStore.setState({ scrollLeft: 200 }));
    expect(onRender).not.toHaveBeenCalled();
    act(() => useDawStore.setState({ scrollLeft: 1500 }));
    expect(onRender).toHaveBeenCalled();
    expect(tiles().map((c) => c.style.left)).toEqual([
      "512px",
      "1024px",
      "1536px",
    ]);
  });

  it("keeps the old pyramid until the new ref is ready, hides on unavailable", () => {
    const view = mount();
    setEntry("source:s1", { status: "generating" } satisfies StatusEntry);
    view.update({ mediaRef: "source:s1" });
    expect(view.tiles()).toHaveLength(3);
    setEntry("source:s1", {
      status: "unavailable",
      reason: "no-media",
    } satisfies StatusEntry);
    expect(view.tiles()).toHaveLength(0);
    setEntry("source:s1", ready("b2".repeat(10)));
    expect(view.tiles()).toHaveLength(3);
  });

  it("anchors tiles to the media, so a trim only moves them", () => {
    // Media starts 1.5 s (150 px) in: tile edges land at k·512 − 150.
    const { tiles } = mount({ mediaStartSec: 1.5 });
    expect(tiles()[0]!.style.left).toBe("0px");
    expect(tiles()[1]!.style.left).toBe("362px");
    expect(rasters()[0]!.tile).toBe(0);
  });

  it("washes quiet stretches from pyramid data at detail zoom", () => {
    // All bins are 1000/32767 ≈ 0.03: quiet everywhere.
    const { container } = mount({ zoom: 100 });
    const bands = container.querySelectorAll(".clip-waveform-quiet");
    expect(bands.length).toBe(1);
    const coarse = mount({ zoom: 4 });
    expect(
      coarse.container.querySelectorAll(".clip-waveform-quiet"),
    ).toHaveLength(0);
  });

  it("hides the quiet wash when Silence shading is off", () => {
    useDawStore.setState({
      layers: { ...useDawStore.getState().layers, showSilence: false },
    });
    const { container } = mount({ zoom: 100 });
    expect(container.querySelectorAll(".clip-waveform-quiet")).toHaveLength(0);
  });

  it("drops queued fetch interest once its render job is already queued", () => {
    mount();
    const sent = rasters().length;
    // Same key, new object: the layer re-renders and its layout effect runs.
    setEntry("track:host", ready());
    expect(rasters()).toHaveLength(sent);
    expect(state.tileRequests).toHaveLength(0);
  });

  it.each(["dropped", "failed"] as const)(
    "asks again for a wanted tile the client reports %s",
    (which) => {
      mount();
      const key = rasters()[0]!.key;
      state.rasters = rasters().filter((r) => r.key !== key);
      const before = rasters().length;
      act(() => {
        for (const fn of state[which]) {
          fn("not-a-tile-of-this-layer");
        }
      });
      expect(rasters()).toHaveLength(before);
      act(() => {
        for (const fn of state[which]) {
          fn(key);
        }
      });
      expect(rasters().filter((r) => r.key === key)).toHaveLength(1);
    },
  );

  it("asks for a held pyramid under its own ref, and drops it on a project change", () => {
    const view = mount();
    setEntry("source:s1", { status: "generating" } satisfies StatusEntry);
    state.rasters = [];
    state.tileRequests = [];
    view.update({ mediaRef: "source:s1" });
    expect(view.tiles()).toHaveLength(3);
    expect(state.tileRequests.length).toBeGreaterThan(0);
    expect(new Set(state.tileRequests.map((r) => r.ref))).toEqual(
      new Set(["track:host"]),
    );
    act(() => useDawStore.setState({ projectPath: "/tmp/q.json" }));
    expect(view.tiles()).toHaveLength(0);
  });

  it("reuses the quiet wash when a render changes no pyramid data", () => {
    const { onRender } = mount({ zoom: 100 });
    const before = quiet.calls;
    onRender.mockClear();
    act(() => useDawStore.setState({ waveformAmpZoom: 2 }));
    expect(onRender).toHaveBeenCalled();
    expect(quiet.calls).toBe(before);
  });

  it("draws dialogue lanes in dB under Auto, and other roles linear", () => {
    mount({ role: "dialogue" });
    const dialogueKey = rasters()[0]!.job.scale;
    expect(dialogueKey).toBe("log");
    state.rasters = [];
    mount({ role: "music" });
    expect(rasters()[0]!.job.scale).toBe("linear");
  });

  it("forces the store scale on every role", () => {
    useDawStore.setState({ waveformScale: "linear" });
    mount({ role: "dialogue" });
    expect(rasters()[0]!.job.scale).toBe("linear");
  });

  it("scales post-fader gain into the job amplitude, only when the flag is on", () => {
    mount({ gainDb: -6 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(1, 5);
    state.rasters = [];
    useDawStore.setState({ waveformPostFader: true });
    mount({ gainDb: -6 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (-6 / 20), 5);
    state.rasters = [];
    mount({ gainDb: -6.2 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (-6 / 20), 5);
  });

  it("scales by the clip gain with the post-fader chip off, and rounds it to 0.5 dB", () => {
    mount({ clipGainDb: 6 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (6 / 20), 5);
    state.rasters = [];
    mount({ clipGainDb: 6.2 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (6 / 20), 5);
  });

  it("adds the track gain to the clip gain only post-fader", () => {
    mount({ gainDb: -6, clipGainDb: 6 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (6 / 20), 5);
    state.rasters = [];
    useDawStore.setState({ waveformPostFader: true });
    mount({ gainDb: -6, clipGainDb: 6 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(1, 5);
  });

  it("rounds the summed clip and track gain once to 0.5 dB", () => {
    useDawStore.setState({ waveformPostFader: true });
    mount({ gainDb: 0.2, clipGainDb: 0.2 });
    expect(rasters()[0]!.job.ampZoom).toBeCloseTo(10 ** (0.5 / 20), 5);
  });

  it("dims the peak edge at coarse zoom, keeps it at fine zoom", () => {
    mount({ zoom: 10 });
    const coarseAlpha = rasters()[0]!.job.edge[3];
    state.rasters = [];
    mount({ zoom: 100 });
    const fineAlpha = rasters()[0]!.job.edge[3];
    expect(coarseAlpha).toBeLessThan(fineAlpha!);
  });

  it("keeps HiDPI paint scale in standard mode and caps DPR to 1 in lite mode", () => {
    vi.stubGlobal("devicePixelRatio", 2);
    setHardwareEnvironmentForTests({
      hardwareConcurrency: 8,
      deviceMemory: 16,
    });
    const view = mount();
    expect(view.tiles()[0]!.width).toBe(1024);
    expect(view.tiles()[0]!.height).toBe(100);
    expect(rasters()[0]!.job).toMatchObject({ cols: 1024, rows: 100 });

    state.rasters = [];
    act(() => {
      setHardwareEnvironmentForTests({ hardwareConcurrency: 2 });
    });
    expect(view.tiles()[0]!.width).toBe(512);
    expect(view.tiles()[0]!.height).toBe(50);
    expect(rasters()[0]!.job).toMatchObject({ cols: 512, rows: 50 });

    view.unmount();
    state.rasters = [];
    setHardwareEnvironmentForTests({
      hardwareConcurrency: 8,
      deviceMemory: 16,
    });
    recordLongTaskForTests(200, 100);
    recordLongTaskForTests(200, 200);
    recordLongTaskForTests(200, 300);
    recordLongTaskForTests(200, 400);
    const underPressure = mount();
    expect(underPressure.tiles()[0]!.width).toBe(512);
    expect(underPressure.tiles()[0]!.height).toBe(50);
  });

  it("does not re-invoke tile canvas refs or replace tile/pcm requests when showSilence toggles", () => {
    useDawStore.setState({
      layers: { ...useDawStore.getState().layers, showSilence: true },
    });
    const view = mount({ zoom: 100 });
    expect(
      view.container.querySelectorAll(".clip-waveform-quiet").length,
    ).toBeGreaterThan(0);

    const tileCallsBefore = state.tileRequestCalls;
    const pcmCallsBefore = state.pcmRequestCalls;
    const mapSetSpy = vi.spyOn(Map.prototype, "set");
    const mapDeleteSpy = vi.spyOn(Map.prototype, "delete");

    try {
      act(() => {
        useDawStore.setState({
          layers: { ...useDawStore.getState().layers, showSilence: false },
        });
      });
      expect(
        view.container.querySelectorAll(".clip-waveform-quiet"),
      ).toHaveLength(0);
      expect(state.tileRequestCalls).toBe(tileCallsBefore);
      expect(state.pcmRequestCalls).toBe(pcmCallsBefore);
      expect(
        mapSetSpy.mock.calls.filter(
          ([, value]) => value instanceof HTMLCanvasElement,
        ),
      ).toHaveLength(0);
      expect(mapDeleteSpy).not.toHaveBeenCalled();

      act(() => {
        useDawStore.setState({
          layers: { ...useDawStore.getState().layers, showSilence: true },
        });
      });
      expect(
        view.container.querySelectorAll(".clip-waveform-quiet").length,
      ).toBeGreaterThan(0);
      expect(state.tileRequestCalls).toBe(tileCallsBefore);
      expect(state.pcmRequestCalls).toBe(pcmCallsBefore);
      expect(
        mapSetSpy.mock.calls.filter(
          ([, value]) => value instanceof HTMLCanvasElement,
        ),
      ).toHaveLength(0);
    } finally {
      mapSetSpy.mockRestore();
      mapDeleteSpy.mockRestore();
    }
  });

  it("ignores subscribeRasterDone events for unrelated off-clip tiles sharing mediaKey", () => {
    const view = mount();
    const req = rasters()[0]!;
    view.onRender.mockClear();

    const unrelatedEntry: BitmapEntry = {
      bitmap: { close: vi.fn() } as unknown as ImageBitmap,
      width: 512,
      height: 50,
      group: req.group,
      zoom: req.zoom,
      tile: 99,
      provisional: false,
    };
    act(() => {
      for (const fn of state.done)
        fn("k-track-host|99|offclip", unrelatedEntry);
    });
    expect(view.onRender).not.toHaveBeenCalled();

    const wantedEntry: BitmapEntry = { ...unrelatedEntry, tile: req.tile };
    act(() => {
      for (const fn of state.done) fn(req.key, wantedEntry);
    });
    expect(view.onRender).toHaveBeenCalledTimes(1);
  });
});
