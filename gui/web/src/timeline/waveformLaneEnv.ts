import {
  createContext,
  type MutableRefObject,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useDevicePixelRatio } from "../hooks/useDevicePixelRatio";
import type { ResolvedTheme } from "../hooks/useTheme";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import { useResizeObserver } from "../ui/useResizeObserver";
import { RENDER_TILE_CSS_PX } from "../utils/timelineZoom.generated";
import { subscribePcm } from "../waveform/pcmStore";
import { subscribePyramid } from "../waveform/pyramidStore";
import {
  useWaveformQualityTier,
  type WaveformQualityTier,
} from "../waveform/qualityTier";
import {
  subscribeRasterDone,
  subscribeRasterDropped,
  subscribeRasterFailed,
} from "../waveform/rasterClient";
import {
  isReady,
  type MediaRef,
  type ReadyEntry,
  type StatusEntry,
  type WaveformKind,
  type WaveformScaleMode,
  type WaveformStyle,
} from "../waveform/types";
import {
  cachedWaveformStyle,
  useResolvedTheme,
  waveformStyle,
} from "./waveformTheme";

export type HeldReady = {
  projectPath: string;
  ref: MediaRef;
  entry: ReadyEntry;
};

export interface LaneRasterSubscriber {
  wanted: { current: ReadonlySet<string> };
  wantedSpan: {
    current: { group: string; minSec: number; maxSec: number } | null;
  };
  bumpData: () => void;
  bumpPyramid: () => void;
}

export interface LaneWaveformEnv {
  readonly projectPath: string;
  readonly ampZoom: number;
  readonly scaleMode: WaveformScaleMode;
  readonly postFader: boolean;
  readonly showSilence: boolean;
  readonly theme: ResolvedTheme;
  readonly dprReal: number;
  readonly qualityTier: WaveformQualityTier;
  readonly heightCss: number;
  readonly usesBridgedStatus: boolean;
  registerLayerEl: (el: HTMLDivElement) => void;
  unregisterLayerEl: (el: HTMLDivElement) => void;
  getViewport: () => { scrollLeft: number; viewportWidth: number };
  subscribeViewport: (listener: () => void) => () => void;
  getSharedEnv: (colorVar: string) => SharedWaveformEnv;
  subscribeRaster: (mediaKey: string, sub: LaneRasterSubscriber) => () => void;
  getStatus: (kind: WaveformKind, ref: MediaRef) => StatusEntry | null;
  subscribeStatus: (
    kind: WaveformKind,
    ref: MediaRef,
    listener: () => void,
  ) => () => void;
  publishStatus: (
    kind: WaveformKind,
    ref: MediaRef,
    entry: StatusEntry | null,
    notify?: boolean,
  ) => boolean;
  notifyStatus: (kind: WaveformKind, ref: MediaRef) => void;
}

export interface SharedWaveformEnv {
  readonly projectPath: string;
  readonly ampZoom: number;
  readonly scaleMode: WaveformScaleMode;
  readonly postFader: boolean;
  readonly showSilence: boolean;
  readonly dprReal: number;
  readonly qualityTier: WaveformQualityTier;
  readonly heightCss: number;
  readonly style: WaveformStyle | null;
  readonly layerRef: (el: HTMLDivElement | null) => void;
}

const LaneWaveformEnvContext = createContext<LaneWaveformEnv | null>(null);

const lastClipHeightByLaneHeight = new Map<number, number>();

export const LaneWaveformEnvProvider = LaneWaveformEnvContext.Provider;

export function useLaneWaveformEnv(): LaneWaveformEnv | null {
  return useContext(LaneWaveformEnvContext);
}

function keyPrefix(key: string): string {
  const sep = key.indexOf("|");
  return sep > 0 ? key.slice(0, sep) : "";
}

/** Resolve next held ready entry for `(projectPath, ref, entry)`. */
export function nextHeldReady(
  prev: HeldReady | null,
  projectPath: string,
  ref: MediaRef,
  entry: StatusEntry | null,
): HeldReady | null {
  if (isReady(entry)) {
    return prev?.entry === entry &&
      prev.ref === ref &&
      prev.projectPath === projectPath
      ? prev
      : { projectPath, ref, entry };
  }
  if (entry?.status === "unavailable" || prev?.projectPath !== projectPath) {
    return null;
  }
  return prev;
}

function createLaneRasterRegistry() {
  const byMedia = new Map<string, Set<LaneRasterSubscriber>>();
  const dataUnsubs = new Map<string, () => void>();
  let globalUnsubs: (() => void)[] | null = null;

  const ensureGlobals = () => {
    if (globalUnsubs) return;
    const notifyKeyed = (key: string) => {
      const subs = byMedia.get(keyPrefix(key));
      if (!subs) return;
      for (const sub of subs) {
        if (sub.wanted.current.has(key)) sub.bumpData();
      }
    };
    globalUnsubs = [
      subscribeRasterDone((key, entry) => {
        const mediaKey = entry ? keyPrefix(entry.group) : keyPrefix(key);
        const subs = byMedia.get(mediaKey);
        if (!subs) return;
        for (const sub of subs) {
          if (sub.wanted.current.has(key)) {
            sub.bumpData();
            continue;
          }
          if (!entry) {
            sub.bumpData();
            continue;
          }
          const span = sub.wantedSpan.current;
          if (
            span &&
            entry.group === span.group &&
            ((entry.tile + 1) * RENDER_TILE_CSS_PX) / entry.zoom >
              span.minSec &&
            (entry.tile * RENDER_TILE_CSS_PX) / entry.zoom < span.maxSec
          ) {
            sub.bumpData();
          }
        }
      }),
      subscribeRasterDropped(notifyKeyed),
      subscribeRasterFailed(notifyKeyed),
    ];
  };

  const ensureMedia = (mediaKey: string) => {
    if (dataUnsubs.has(mediaKey)) return;
    const offPyr = subscribePyramid(mediaKey, () => {
      const subs = byMedia.get(mediaKey);
      if (!subs) return;
      for (const sub of subs) sub.bumpPyramid();
    });
    const offPcm = subscribePcm(mediaKey, () => {
      const subs = byMedia.get(mediaKey);
      if (!subs) return;
      for (const sub of subs) sub.bumpData();
    });
    dataUnsubs.set(mediaKey, () => {
      offPyr();
      offPcm();
    });
  };

  return (mediaKey: string, sub: LaneRasterSubscriber) => {
    let subs = byMedia.get(mediaKey);
    if (!subs) {
      subs = new Set();
      byMedia.set(mediaKey, subs);
      ensureMedia(mediaKey);
    }
    subs.add(sub);
    ensureGlobals();
    return () => {
      const current = byMedia.get(mediaKey);
      if (!current) return;
      current.delete(sub);
      if (current.size === 0) {
        byMedia.delete(mediaKey);
        dataUnsubs.get(mediaKey)?.();
        dataUnsubs.delete(mediaKey);
      }
      if (byMedia.size === 0 && globalUnsubs) {
        for (const off of globalUnsubs) off();
        globalUnsubs = null;
      }
    };
  };
}

function createLaneStatusRegistry() {
  const entryByKey = new Map<string, StatusEntry | null>();
  const listenersByKey = new Map<string, Set<() => void>>();
  const keyOf = (kind: WaveformKind, ref: MediaRef) => `${kind}\0${ref}`;

  return {
    getStatus: (kind: WaveformKind, ref: MediaRef): StatusEntry | null =>
      entryByKey.get(keyOf(kind, ref)) ?? null,
    subscribe: (
      kind: WaveformKind,
      ref: MediaRef,
      listener: () => void,
    ): (() => void) => {
      const k = keyOf(kind, ref);
      let set = listenersByKey.get(k);
      if (!set) {
        set = new Set();
        listenersByKey.set(k, set);
      }
      set.add(listener);
      return () => {
        set.delete(listener);
        if (set.size === 0) listenersByKey.delete(k);
      };
    },
    publish: (
      kind: WaveformKind,
      ref: MediaRef,
      entry: StatusEntry | null,
      notify = true,
    ): boolean => {
      const k = keyOf(kind, ref);
      const prev = entryByKey.get(k) ?? null;
      if (prev === entry) return false;
      entryByKey.set(k, entry);
      if (notify) {
        const listeners = listenersByKey.get(k);
        if (listeners) {
          for (const fn of listeners) fn();
        }
      }
      return true;
    },
    notify: (kind: WaveformKind, ref: MediaRef) => {
      const listeners = listenersByKey.get(keyOf(kind, ref));
      if (listeners) {
        for (const fn of listeners) fn();
      }
    },
  };
}

function useLaneWaveformHeightObserver(laneHeight: number) {
  const mountedElsRef = useRef(new Set<HTMLDivElement>());
  const observedElRef = useRef<HTMLDivElement | null>(null);
  const [observedEl, setObservedEl] = useState<HTMLDivElement | null>(null);
  const [heightCss, setHeightCss] = useState(
    () => lastClipHeightByLaneHeight.get(laneHeight) ?? 0,
  );
  const heightCssRef = useRef(heightCss);
  heightCssRef.current = heightCss;

  const syncHeightFromEl = useCallback(
    (el: HTMLDivElement | null) => {
      if (!el) {
        if (heightCssRef.current !== 0) {
          heightCssRef.current = 0;
          setHeightCss(0);
        }
        return;
      }
      const nextHeight = el.clientHeight;
      if (nextHeight > 0) {
        lastClipHeightByLaneHeight.set(laneHeight, nextHeight);
      }
      if (nextHeight !== heightCssRef.current) {
        heightCssRef.current = nextHeight;
        setHeightCss(nextHeight);
      }
    },
    [laneHeight],
  );

  useResizeObserver(observedEl, () => {
    if (observedElRef.current) {
      syncHeightFromEl(observedElRef.current);
    }
  });

  const attachObservedEl = useCallback(
    (el: HTMLDivElement | null) => {
      observedElRef.current = el;
      setObservedEl(el);
      syncHeightFromEl(el);
    },
    [syncHeightFromEl],
  );

  const registerLayerEl = useCallback(
    (el: HTMLDivElement) => {
      mountedElsRef.current.add(el);
      if (observedElRef.current == null) {
        attachObservedEl(el);
      }
    },
    [attachObservedEl],
  );

  const unregisterLayerEl = useCallback(
    (el: HTMLDivElement) => {
      mountedElsRef.current.delete(el);
      if (observedElRef.current === el) {
        const replacement = mountedElsRef.current.values().next().value ?? null;
        attachObservedEl(replacement);
      }
    },
    [attachObservedEl],
  );

  return { heightCss, registerLayerEl, unregisterLayerEl };
}

function useLaneViewportSubscription() {
  const viewportListenersRef = useRef(new Set<() => void>());
  const viewportRef = useRef<{
    scrollLeft: number;
    viewportWidth: number;
  } | null>(null);
  useEffect(() => {
    const initial = useDawStore.getState();
    let prevScroll = initial.scrollLeft;
    let prevWidth = initial.timelineViewportWidth;
    viewportRef.current = { scrollLeft: prevScroll, viewportWidth: prevWidth };
    const unsub = useDawStore.subscribe((s) => {
      if (
        s.scrollLeft === prevScroll &&
        s.timelineViewportWidth === prevWidth
      ) {
        return;
      }
      prevScroll = s.scrollLeft;
      prevWidth = s.timelineViewportWidth;
      viewportRef.current = {
        scrollLeft: prevScroll,
        viewportWidth: prevWidth,
      };
      for (const listener of viewportListenersRef.current) {
        listener();
      }
    });
    return () => {
      unsub();
      viewportRef.current = null;
    };
  }, []);
  const getViewport = useCallback(() => {
    if (viewportRef.current) return viewportRef.current;
    const s = useDawStore.getState();
    return {
      scrollLeft: s.scrollLeft,
      viewportWidth: s.timelineViewportWidth,
    };
  }, []);
  const subscribeViewport = useCallback((listener: () => void) => {
    viewportListenersRef.current.add(listener);
    return () => {
      viewportListenersRef.current.delete(listener);
    };
  }, []);
  return { getViewport, subscribeViewport };
}

function buildSharedWaveformEnvGetter(opts: {
  projectPath: string;
  ampZoom: LaneWaveformEnv["ampZoom"];
  scaleMode: LaneWaveformEnv["scaleMode"];
  postFader: boolean;
  showSilence: boolean;
  theme: ResolvedTheme;
  dprReal: number;
  qualityTier: LaneWaveformEnv["qualityTier"];
  heightCss: number;
  registerLayerEl: (el: HTMLDivElement) => void;
  unregisterLayerEl: (el: HTMLDivElement) => void;
  fallbackStyles: Record<string, WaveformStyle>;
  fallbackStylesRef: MutableRefObject<Record<string, WaveformStyle>>;
  setFallbackStyles: React.Dispatch<
    React.SetStateAction<Record<string, WaveformStyle>>
  >;
  layerRefCache: MutableRefObject<{
    theme: ResolvedTheme;
    reg: (el: HTMLDivElement) => void;
    unreg: (el: HTMLDivElement) => void;
    byColor: Map<string, (el: HTMLDivElement | null) => void>;
  } | null>;
}) {
  const {
    projectPath,
    ampZoom,
    scaleMode,
    postFader,
    showSilence,
    theme,
    dprReal,
    qualityTier,
    heightCss,
    registerLayerEl,
    unregisterLayerEl,
    fallbackStyles,
    fallbackStylesRef,
    setFallbackStyles,
    layerRefCache,
  } = opts;
  if (
    !layerRefCache.current ||
    layerRefCache.current.theme !== theme ||
    layerRefCache.current.reg !== registerLayerEl ||
    layerRefCache.current.unreg !== unregisterLayerEl
  ) {
    layerRefCache.current = {
      theme,
      reg: registerLayerEl,
      unreg: unregisterLayerEl,
      byColor: new Map(),
    };
  }
  const refByColor = layerRefCache.current.byColor;
  const sharedCache = new Map<string, SharedWaveformEnv>();

  const layerRefFor = (colorVar: string) => {
    let cb = refByColor.get(colorVar);
    if (!cb) {
      cb = (el: HTMLDivElement | null) => {
        if (!el) return;
        registerLayerEl(el);
        const cacheKey = `${theme}|${colorVar}`;
        if (
          !cachedWaveformStyle(colorVar, theme) &&
          !fallbackStylesRef.current[cacheKey]
        ) {
          const resolved = waveformStyle(el, colorVar, theme);
          fallbackStylesRef.current = {
            ...fallbackStylesRef.current,
            [cacheKey]: resolved,
          };
          setFallbackStyles((prev) =>
            prev[cacheKey] ? prev : { ...prev, [cacheKey]: resolved },
          );
        }
        return () => {
          unregisterLayerEl(el);
        };
      };
      refByColor.set(colorVar, cb);
    }
    return cb;
  };

  return (colorVar: string): SharedWaveformEnv => {
    const existing = sharedCache.get(colorVar);
    if (existing) return existing;
    const cacheKey = `${theme}|${colorVar}`;
    const style =
      cachedWaveformStyle(colorVar, theme) ?? fallbackStyles[cacheKey] ?? null;
    const built: SharedWaveformEnv = {
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      dprReal,
      qualityTier,
      heightCss,
      style,
      layerRef: layerRefFor(colorVar),
    };
    sharedCache.set(colorVar, built);
    return built;
  };
}

/**
 * Subscribe once per lane to shared waveform store settings, theme, DPR,
 * quality tier, viewport scroll/width, raster/pyramid/PCM events, and a single
 * ResizeObserver for clip-waveform height.
 */
export function useLaneWaveformEnvBuilder(
  laneHeight: number,
  options?: { bridgedStatus?: boolean },
): LaneWaveformEnv {
  const bridgedStatus = options?.bridgedStatus ?? false;
  const {
    projectPath,
    waveformAmpZoom: ampZoom,
    waveformScale: scaleMode,
    waveformPostFader: postFader,
  } = useDaw(
    pickDaw(
      "projectPath",
      "waveformAmpZoom",
      "waveformScale",
      "waveformPostFader",
    ),
  );
  const showSilence = useDawStore((s) => s.layers.showSilence);
  const theme = useResolvedTheme();
  const dprReal = useDevicePixelRatio();
  const qualityTier = useWaveformQualityTier();
  const { heightCss, registerLayerEl, unregisterLayerEl } =
    useLaneWaveformHeightObserver(laneHeight);
  const [fallbackStyles, setFallbackStyles] = useState<
    Record<string, WaveformStyle>
  >({});
  const fallbackStylesRef = useRef(fallbackStyles);
  fallbackStylesRef.current = fallbackStyles;
  const layerRefCache = useRef<{
    theme: ResolvedTheme;
    reg: (el: HTMLDivElement) => void;
    unreg: (el: HTMLDivElement) => void;
    byColor: Map<string, (el: HTMLDivElement | null) => void>;
  } | null>(null);
  const { getViewport, subscribeViewport } = useLaneViewportSubscription();
  const [subscribeRaster] = useState(createLaneRasterRegistry);
  const [statusRegistry] = useState(createLaneStatusRegistry);
  const getSharedEnv = useMemo(
    () =>
      buildSharedWaveformEnvGetter({
        projectPath,
        ampZoom,
        scaleMode,
        postFader,
        showSilence,
        theme,
        dprReal,
        qualityTier,
        heightCss,
        registerLayerEl,
        unregisterLayerEl,
        fallbackStyles,
        fallbackStylesRef,
        setFallbackStyles,
        layerRefCache,
      }),
    [
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      theme,
      dprReal,
      qualityTier,
      heightCss,
      registerLayerEl,
      unregisterLayerEl,
      fallbackStyles,
    ],
  );
  return useMemo<LaneWaveformEnv>(
    () => ({
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      theme,
      dprReal,
      qualityTier,
      heightCss,
      usesBridgedStatus: bridgedStatus,
      registerLayerEl,
      unregisterLayerEl,
      getViewport,
      subscribeViewport,
      getSharedEnv,
      subscribeRaster,
      getStatus: statusRegistry.getStatus,
      subscribeStatus: statusRegistry.subscribe,
      publishStatus: statusRegistry.publish,
      notifyStatus: statusRegistry.notify,
    }),
    [
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      theme,
      dprReal,
      qualityTier,
      heightCss,
      bridgedStatus,
      registerLayerEl,
      unregisterLayerEl,
      getViewport,
      subscribeViewport,
      getSharedEnv,
      subscribeRaster,
      statusRegistry,
    ],
  );
}

/**
 * Measure a new layer before paint so split clips can draw cached tiles in
 * their first frame, and follow resizes on the element itself.
 */
function useLayerHeight(el: HTMLElement | null): number {
  const [height, setHeight] = useState(0);
  useLayoutEffect(() => {
    if (el) setHeight(el.clientHeight);
  }, [el]);
  useResizeObserver(el, () => {
    if (el) {
      setHeight(el.clientHeight);
    }
  });
  return height;
}

/** Standalone per-layer environment used outside `TrackLane` (e.g. JoinBlend, tests). */
export function useStandaloneSharedWaveformEnv(
  colorVar: string,
): SharedWaveformEnv {
  const projectPath = useDawStore((s) => s.projectPath);
  const ampZoom = useDawStore((s) => s.waveformAmpZoom);
  const scaleMode = useDawStore((s) => s.waveformScale);
  const postFader = useDawStore((s) => s.waveformPostFader);
  const showSilence = useDawStore((s) => s.layers.showSilence);
  const theme = useResolvedTheme();
  const dprReal = useDevicePixelRatio();
  const qualityTier = useWaveformQualityTier();
  const [el, setEl] = useState<HTMLDivElement | null>(null);
  const heightCss = useLayerHeight(el);
  const style = useMemo<WaveformStyle | null>(
    () => (el ? waveformStyle(el, colorVar, theme) : null),
    [el, colorVar, theme],
  );
  return useMemo<SharedWaveformEnv>(
    () => ({
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      dprReal,
      qualityTier,
      heightCss,
      style,
      layerRef: setEl,
    }),
    [
      projectPath,
      ampZoom,
      scaleMode,
      postFader,
      showSilence,
      dprReal,
      qualityTier,
      heightCss,
      style,
    ],
  );
}
