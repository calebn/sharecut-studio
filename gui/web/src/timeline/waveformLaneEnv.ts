import {
  createContext,
  useCallback,
  useContext,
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
import {
  useWaveformQualityTier,
  type WaveformQualityTier,
} from "../waveform/qualityTier";
import type { WaveformScaleMode, WaveformStyle } from "../waveform/types";
import {
  cachedWaveformStyle,
  useResolvedTheme,
  waveformStyle,
} from "./waveformTheme";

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
  registerLayerEl: (el: HTMLDivElement) => void;
  unregisterLayerEl: (el: HTMLDivElement) => void;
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

/**
 * Subscribe once per lane to shared waveform store settings, theme, DPR,
 * quality tier, and a single ResizeObserver for clip-waveform height.
 */
export function useLaneWaveformEnvBuilder(laneHeight: number): LaneWaveformEnv {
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

  const mountedElsRef = useRef(new Set<HTMLDivElement>());
  const observedElRef = useRef<HTMLDivElement | null>(null);
  const [observedEl, setObservedEl] = useState<HTMLDivElement | null>(null);
  const [heightCss, setHeightCss] = useState(
    () => lastClipHeightByLaneHeight.get(laneHeight) ?? 0,
  );

  const registerLayerEl = useCallback(
    (el: HTMLDivElement) => {
      mountedElsRef.current.add(el);
      if (observedElRef.current == null) {
        observedElRef.current = el;
        setObservedEl(el);
        const nextHeight = el.clientHeight;
        if (nextHeight > 0) {
          lastClipHeightByLaneHeight.set(laneHeight, nextHeight);
        }
        setHeightCss((prev) => (prev === nextHeight ? prev : nextHeight));
      }
    },
    [laneHeight],
  );

  const unregisterLayerEl = useCallback(
    (el: HTMLDivElement) => {
      mountedElsRef.current.delete(el);
      if (observedElRef.current === el) {
        const replacement = mountedElsRef.current.values().next().value ?? null;
        observedElRef.current = replacement;
        setObservedEl(replacement);
        if (replacement) {
          const nextHeight = replacement.clientHeight;
          if (nextHeight > 0) {
            lastClipHeightByLaneHeight.set(laneHeight, nextHeight);
          }
          setHeightCss((prev) => (prev === nextHeight ? prev : nextHeight));
        } else {
          setHeightCss((prev) => (prev === 0 ? prev : 0));
        }
      }
    },
    [laneHeight],
  );

  useLayoutEffect(() => {
    if (observedEl) {
      const nextHeight = observedEl.clientHeight;
      if (nextHeight > 0) {
        lastClipHeightByLaneHeight.set(laneHeight, nextHeight);
      }
      setHeightCss((prev) => (prev === nextHeight ? prev : nextHeight));
    }
  }, [observedEl, laneHeight]);

  useResizeObserver(observedEl, () => {
    if (observedEl) {
      const nextHeight = observedEl.clientHeight;
      if (nextHeight > 0) {
        lastClipHeightByLaneHeight.set(laneHeight, nextHeight);
      }
      setHeightCss((prev) => (prev === nextHeight ? prev : nextHeight));
    }
  });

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
      registerLayerEl,
      unregisterLayerEl,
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
    ],
  );
}

/** Resolve cached or DOM style and height from a lane's shared `LaneWaveformEnv`. */
export function useLaneSharedWaveformEnv(
  env: LaneWaveformEnv,
  colorVar: string,
): SharedWaveformEnv {
  const cacheKey = `${env.theme}|${colorVar}`;
  const cachedStyle = cachedWaveformStyle(colorVar, env.theme);
  const [fallbackStyle, setFallbackStyle] = useState<{
    key: string;
    style: WaveformStyle;
  } | null>(null);
  const style =
    cachedStyle ??
    (fallbackStyle?.key === cacheKey ? fallbackStyle.style : null);
  const lastElRef = useRef<HTMLDivElement | null>(null);

  const layerRef = useCallback(
    (el: HTMLDivElement | null) => {
      if (el) {
        lastElRef.current = el;
        env.registerLayerEl(el);
        if (!cachedWaveformStyle(colorVar, env.theme)) {
          const resolved = waveformStyle(el, colorVar, env.theme);
          setFallbackStyle({
            key: `${env.theme}|${colorVar}`,
            style: resolved,
          });
        }
      } else if (lastElRef.current) {
        env.unregisterLayerEl(lastElRef.current);
        lastElRef.current = null;
      }
    },
    [env, colorVar],
  );

  return useMemo<SharedWaveformEnv>(
    () => ({
      projectPath: env.projectPath,
      ampZoom: env.ampZoom,
      scaleMode: env.scaleMode,
      postFader: env.postFader,
      showSilence: env.showSilence,
      dprReal: env.dprReal,
      qualityTier: env.qualityTier,
      heightCss: env.heightCss,
      style,
      layerRef,
    }),
    [env, style, layerRef],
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
