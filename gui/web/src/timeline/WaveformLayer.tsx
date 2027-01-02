import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useMountedRef } from "../hooks/useMountedRef";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  MIN_CLIP_CSS_PX,
  QUIET_WASH_MIN_ZOOM_PX_PER_SEC,
  RENDER_TILE_CSS_PX,
} from "../utils/timelineZoom.generated";
import { bitmapCache } from "../waveform/bitmapCache";
import {
  getPcm,
  type PcmQueueRequest,
  replacePcmRequests,
  subscribePcm,
} from "../waveform/pcmStore";
import { binRangeForFrames } from "../waveform/pyramidMath";
import {
  getBins,
  hasBins,
  PRIORITY_OVERSCAN,
  PRIORITY_VISIBLE,
  replaceTileRequests,
  subscribePyramid,
  type TileQueueRequest,
} from "../waveform/pyramidStore";
import {
  hasRaster,
  requestRaster,
  subscribeRasterDone,
  subscribeRasterDropped,
  subscribeRasterFailed,
} from "../waveform/rasterClient";
import {
  drawLevel,
  heightDevice,
  pcmBlocksFor,
  placeholderMapping,
  rasterMode,
  renderScale,
  styleKey,
  type TileIdentity,
  type TileRect,
  tileFrames,
  tileGroup,
  tileKey,
  tileOrigin,
  tileRect,
  visibleTileRange,
} from "../waveform/renderTiles";
import { coarsePeakEdge } from "../waveform/shade";
import { useWaveformStatus } from "../waveform/statusStore";
import {
  isReady,
  type MediaRef,
  postFaderDisplayGain,
  type RasterJob,
  type ReadyEntry,
  resolveWaveformScale,
  type WaveformKind,
} from "../waveform/types";
import { quietBandsInView } from "./quietWash";
import { timelineTestIds } from "./selectors";
import {
  type HeldReady,
  type LaneRasterSubscriber,
  type LaneWaveformEnv,
  nextHeldReady,
  type SharedWaveformEnv,
  useLaneWaveformEnv,
  useStandaloneSharedWaveformEnv,
} from "./waveformLaneEnv";

type Props = {
  viewport?: { scrollLeft: number; width: number };
  mediaRef: MediaRef;
  kind: WaveformKind;
  /** Media time (s) at the clip's left edge (preview-aware). */
  mediaStartSec: number;
  /** Timeline x (css px) and width of the clip's border box. */
  clipLeftCss: number;
  clipWidthCss: number;
  zoom: number;
  /** Lane colour (e.g. `var(--color-clip-dialogue-0)`): keys the cached tints. */
  colorVar: string;
  /** Track role: under Auto, `dialogue` draws in dB (`resolveWaveformScale`). */
  role: string;
  /** Track output gain (dB, `gain_db + fader_db`); drawn only post-fader. */
  gainDb: number;
  /** The clip's own gain (dB); drawn always, not only post-fader. */
  clipGainDb?: number;
  minWidthCss?: number;
};

type Tile = { k: number; rect: TileRect };

function parseRange(range: string): [number, number] | null {
  if (!range) {
    return null;
  }
  const [a, b] = range.split(":").map(Number);
  return [a!, b!];
}

/**
 * The newest ready entry for this layer, with its ref: a new ref's pyramid
 * replaces the old one only once it is ready (a cross-lane `source_id` flip
 * keeps drawing), and data requests use the held ref, so a key is never
 * sent under another ref. `unavailable` or a project change drops it.
 */
function useHeldReady(
  projectPath: string,
  ref: MediaRef,
  entry: ReturnType<typeof useWaveformStatus>,
): HeldReady | null {
  const [held, setHeld] = useState<HeldReady | null>(() =>
    isReady(entry) ? { projectPath, ref, entry } : null,
  );
  const next = nextHeldReady(held, projectPath, ref, entry);
  if (next !== held) {
    setHeld(next);
  }
  return next;
}

function drawBitmap(
  canvas: HTMLCanvasElement,
  draw: (ctx: CanvasRenderingContext2D) => void,
): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return;
  }
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  draw(ctx);
}

/** Quiet wash bands over the mounted tile range. */
function quietBands(
  meta: ReadyEntry | null,
  range: string,
  origin: number,
  zoom: number,
  clipWidthCss: number,
  _pyramidRev: number,
) {
  const r = parseRange(range);
  if (!meta || !r || zoom < QUIET_WASH_MIN_ZOOM_PX_PER_SEC) {
    return [];
  }
  const x0 = Math.max(0, r[0] * RENDER_TILE_CSS_PX + origin);
  const x1 = Math.min(clipWidthCss, (r[1] + 1) * RENDER_TILE_CSS_PX + origin);
  // Clip-relative CSS px to media seconds.
  const sec = (x: number) => (x - origin) / zoom;
  return quietBandsInView(
    meta,
    zoom,
    [sec(x0), sec(x1)],
    [sec(0), sec(clipWidthCss)],
  );
}

/**
 * One clip's waveform: source-anchored render tiles drawn from cached
 * bitmaps, rasterized off the main thread. Moving, trimming or splitting a
 * clip changes only where tiles sit; zoom, DPR, height, amp zoom, scale,
 * post-fader gain or theme pick new tiles, and a nearby cached tile stands
 * in until they arrive.
 */
function WaveformLayerCore({
  mediaRef,
  mediaStartSec,
  clipLeftCss,
  clipWidthCss,
  zoom,
  role,
  gainDb,
  clipGainDb = 0,
  shared,
  held,
  range,
  subscribeRaster,
}: Props & {
  shared: SharedWaveformEnv;
  held: HeldReady | null;
  range: string;
  subscribeRaster?: (mediaKey: string, sub: LaneRasterSubscriber) => () => void;
}) {
  const {
    projectPath,
    ampZoom,
    scaleMode,
    postFader,
    showSilence,
    dprReal,
    qualityTier,
    heightCss,
    style,
    layerRef,
  } = shared;
  const scale = resolveWaveformScale(scaleMode, role);
  const gain =
    ampZoom * postFaderDisplayGain(clipGainDb + (postFader ? gainDb : 0));
  const meta = held?.entry ?? null;
  const dataRef = held?.ref ?? mediaRef;

  const { d } = renderScale(
    qualityTier === "lite" ? Math.min(dprReal, 1) : dprReal,
  );
  const heightDev = heightDevice(heightCss, d);
  const origin = tileOrigin({ clipLeftCss, mediaStartSec, zoom, dprReal });
  const wanted = useRef(new Set<string>());
  const wantedSpan = useRef<{
    group: string;
    minSec: number;
    maxSec: number;
  } | null>(null);
  const [dataRev, bumpData] = useReducer((n: number) => n + 1, 0);
  // Bumps when this media's pyramid tiles land: the only data the quiet wash
  // reads (PCM and raster-done events re-render the layer but reuse it).
  const [pyramidRev, bumpPyramid] = useReducer((n: number) => n + 1, 0);
  const mediaKey = meta?.key ?? "";
  const identity = useMemo<TileIdentity | null>(
    () =>
      meta && style && heightDev > 0
        ? {
            mediaKey: meta.key,
            zoom,
            d,
            heightDev,
            styleKey: styleKey(style, scale),
            ampZoom: gain,
          }
        : null,
    [meta, style, scale, heightDev, zoom, d, gain],
  );
  const ready = identity != null;
  const tiles = useMemo<Tile[]>(() => {
    const r = parseRange(range);
    if (!r || !ready) {
      return [];
    }
    const out: Tile[] = [];
    for (let k = r[0]; k <= r[1]; k++) {
      const rect = tileRect(k, origin, clipWidthCss, d);
      if (rect) {
        out.push({ k, rect });
      }
    }
    return out;
  }, [range, ready, origin, clipWidthCss, d]);

  const activeSubs = Boolean(mediaKey) && heightDev > 0 && tiles.length > 0;
  useEffect(() => {
    if (!activeSubs) {
      return;
    }
    if (subscribeRaster) {
      return subscribeRaster(mediaKey, {
        wanted,
        wantedSpan,
        bumpData,
        bumpPyramid,
      });
    }
    const prefix = `${mediaKey}|`;
    const askAgain = (key: string) => {
      if (wanted.current.has(key)) {
        bumpData();
      }
    };
    const offs = [
      subscribePyramid(mediaKey, bumpPyramid),
      subscribePcm(mediaKey, bumpData),
      subscribeRasterDone((key, entry) => {
        if (wanted.current.has(key)) {
          bumpData();
          return;
        }
        if (!entry) {
          if (key.startsWith(prefix)) bumpData();
          return;
        }
        const span = wantedSpan.current;
        if (
          span &&
          entry.group === span.group &&
          ((entry.tile + 1) * RENDER_TILE_CSS_PX) / entry.zoom > span.minSec &&
          (entry.tile * RENDER_TILE_CSS_PX) / entry.zoom < span.maxSec
        ) {
          bumpData();
        }
      }),
      subscribeRasterDropped(askAgain),
      subscribeRasterFailed(askAgain),
    ];
    return () => {
      for (const off of offs) {
        off();
      }
    };
  }, [activeSubs, mediaKey, subscribeRaster]);

  const canvases = useRef(new Map<number, HTMLCanvasElement>());
  const tileRefCallbacks = useRef(
    new Map<number, (canvas: HTMLCanvasElement | null) => void>(),
  );
  const drawn = useRef(new WeakMap<HTMLCanvasElement, string>());
  const mounted = useMountedRef();
  const fetchOwner = useId();
  const hadTileRequests = useRef(false);
  const hadPcmRequests = useRef(false);
  const tileRefFor = (k: number) => {
    let cb = tileRefCallbacks.current.get(k);
    if (!cb) {
      cb = (canvas: HTMLCanvasElement | null) => {
        if (canvas) {
          canvases.current.set(k, canvas);
        } else {
          canvases.current.delete(k);
        }
      };
      tileRefCallbacks.current.set(k, cb);
    }
    return cb;
  };

  useEffect(
    () => () => {
      if (hadTileRequests.current) {
        hadTileRequests.current = false;
        replaceTileRequests(fetchOwner, []);
      }
      if (hadPcmRequests.current) {
        hadPcmRequests.current = false;
        replacePcmRequests(fetchOwner, []);
      }
    },
    [fetchOwner],
  );

  // Draw what is cached, stand in for the rest, and ask for data and rasters.
  useLayoutEffect(() => {
    if (!meta || !style || !identity) {
      wanted.current = new Set();
      wantedSpan.current = null;
      if (hadTileRequests.current) {
        hadTileRequests.current = false;
        replaceTileRequests(fetchOwner, []);
      }
      if (hadPcmRequests.current) {
        hadPcmRequests.current = false;
        replacePcmRequests(fetchOwner, []);
      }
      return;
    }
    const keys = new Set<string>();
    const tileKeys: string[] = [];
    for (let i = 0; i < tiles.length; i++) {
      const k = tileKey(identity, tiles[i]!.k);
      keys.add(k);
      tileKeys.push(k);
    }
    wanted.current = keys;
    const hasPcm = !isShareProjectKey(projectPath);
    const source = { projectPath, ref: dataRef, meta };
    const tileRequests: TileQueueRequest[] = [];
    const pcmRequests: PcmQueueRequest[] = [];
    const group = tileGroup(identity);
    wantedSpan.current =
      tiles.length > 0 && zoom > 0
        ? {
            group,
            minSec: (tiles[0]!.k * RENDER_TILE_CSS_PX) / zoom,
            maxSec: ((tiles.at(-1)!.k + 1) * RENDER_TILE_CSS_PX) / zoom,
          }
        : null;
    const { scrollLeft, timelineViewportWidth } = useDawStore.getState();
    const viewL = scrollLeft - clipLeftCss;
    const viewR = viewL + timelineViewportWidth;
    for (let ti = 0; ti < tiles.length; ti++) {
      const { k, rect } = tiles[ti]!;
      const canvas = canvases.current.get(k);
      const key = tileKeys[ti]!;
      // A resized canvas is blank, so the drawn tag includes its geometry.
      const tag = `${key}|${rect.sx}|${rect.sw}`;
      if (!canvas || drawn.current.get(canvas) === tag) {
        continue;
      }
      const exact = bitmapCache.get(key);
      if (exact) {
        drawBitmap(canvas, (ctx) =>
          ctx.drawImage(
            exact.bitmap,
            rect.sx,
            0,
            rect.sw,
            heightDev,
            0,
            0,
            rect.sw,
            heightDev,
          ),
        );
        drawn.current.set(canvas, tag);
        continue;
      }
      const stand = bitmapCache.placeholder(group, zoom, k);
      const map =
        stand &&
        placeholderMapping(
          {
            zoom: stand.entry.zoom,
            tile: stand.entry.tile,
            width: stand.entry.width,
          },
          { zoom, tile: k },
        );
      if (stand && map) {
        drawBitmap(canvas, (ctx) =>
          ctx.drawImage(
            stand.entry.bitmap,
            map.sx,
            0,
            map.sw,
            stand.entry.height,
            map.dx * d - rect.sx,
            0,
            map.dw * d,
            heightDev,
          ),
        );
        drawn.current.set(canvas, `~${tag}`);
      }
      const L = k * RENDER_TILE_CSS_PX + origin;
      const priority =
        L < viewR && L + RENDER_TILE_CSS_PX > viewL
          ? PRIORITY_VISIBLE
          : PRIORITY_OVERSCAN;
      // Its exact render is already queued or in flight: don't rebuild (and
      // copy) the job on every data event. This is safe because the tile key
      // fixes the job's data. It holds the media key (bins and PCM are
      // content-addressed by it), zoom, d, height, style (with the scale)
      // and display gain; the coarse peak dim derives from zoom and the
      // media's sample rate. An exact job is built only from complete bins
      // or PCM. Keep any new job input in `tileKey`.
      if (hasRaster(key, false, priority)) {
        continue;
      }
      const frames = tileFrames(k, meta.sample_rate, zoom, d);
      const mode = rasterMode(frames.sppDev, meta.base_spp, hasPcm);
      const base = {
        cols: frames.cols,
        rows: heightDev,
        frameStart: frames.frameStart,
        sppDev: frames.sppDev,
        ampZoom: gain,
        scale,
        core: style.core,
        edge: coarsePeakEdge(style.edge, frames.sppDev / meta.sample_rate),
      };
      const isWanted = () => mounted.current && wanted.current.has(key);
      const submit = (job: RasterJob, provisional: boolean) =>
        requestRaster({
          key,
          job,
          group,
          zoom,
          tile: k,
          provisional,
          priority,
          wanted: isWanted,
        });
      /** Bins of `level` for this tile, requesting missing data tiles. */
      const pyramidJob = (level: number, fetch: boolean): RasterJob | null => {
        const lvl = meta.levels[level];
        const [b0, b1] = binRangeForFrames(
          meta,
          level,
          frames.frameStart,
          frames.frameStart + frames.frames,
        );
        if (!lvl || b1 <= b0) {
          return null;
        }
        if (fetch) {
          const t0 = Math.floor(b0 / meta.bins_per_tile);
          const t1 = Math.floor((b1 - 1) / meta.bins_per_tile);
          tileRequests.push({
            source,
            level,
            tiles: Array.from({ length: t1 - t0 + 1 }, (_, i) => t0 + i),
            priority,
          });
        }
        if (!hasBins(meta, level, b0, b1 - b0)) {
          return null;
        }
        return {
          ...base,
          mode: "pyramid",
          source: {
            kind: "pyramid",
            bins: getBins(meta, level, b0, b1 - b0),
            binStart: b0,
            spp: lvl.spp,
          },
        };
      };
      let exactJob: RasterJob | null = null;
      let firstProvisional = 0;
      if (mode === "pyramid") {
        const level = drawLevel(meta, frames.sppDev);
        const [b0, b1] = binRangeForFrames(
          meta,
          level,
          frames.frameStart,
          frames.frameStart + frames.frames,
        );
        if (b1 <= b0) {
          // Past the end of the media: nothing to draw.
          drawn.current.set(canvas, tag);
          continue;
        }
        exactJob = pyramidJob(level, true);
        firstProvisional = level + 1;
      } else {
        const blocks = pcmBlocksFor(
          frames.frameStart,
          frames.frames,
          meta.total_frames,
        );
        if (!blocks) {
          drawn.current.set(canvas, tag);
          continue;
        }
        pcmRequests.push({
          source: { projectPath, ref: dataRef, key: meta.key },
          b0: blocks[0],
          b1: blocks[1],
          priority,
        });
        const pcm = getPcm(
          meta.key,
          frames.frameStart,
          frames.frames,
          meta.total_frames,
        );
        exactJob = pcm
          ? { ...base, mode, source: { kind: "pcm", ...pcm } }
          : null;
      }
      if (exactJob) {
        submit(exactJob, false);
        continue;
      }
      if (bitmapCache.hasProvisional(key) || hasRaster(key, true, priority)) {
        continue;
      }
      // Coarser data already loaded draws now; the exact tile follows.
      for (let level = firstProvisional; level < meta.levels.length; level++) {
        const job = pyramidJob(level, false);
        if (job) {
          submit(job, true);
          break;
        }
      }
    }
    if (tileRequests.length > 0 || hadTileRequests.current) {
      hadTileRequests.current = tileRequests.length > 0;
      replaceTileRequests(fetchOwner, tileRequests);
    }
    if (pcmRequests.length > 0 || hadPcmRequests.current) {
      hadPcmRequests.current = pcmRequests.length > 0;
      replacePcmRequests(fetchOwner, pcmRequests);
    }
    // `pyramidRev` and `dataRev` bump when new pyramid bins, PCM, or rasters arrive;
    // `mediaRef` re-checks when a prop change keeps holding the previous ref.
  }, [
    meta,
    style,
    identity,
    tiles,
    projectPath,
    dataRef,
    mediaRef,
    clipLeftCss,
    zoom,
    d,
    heightDev,
    origin,
    gain,
    scale,
    fetchOwner,
    mounted,
    pyramidRev,
    dataRev,
  ]);

  // Only the tile range, geometry or loaded pyramid tiles change the bands.
  const quiet = useMemo(() => {
    return showSilence
      ? quietBands(meta, range, origin, zoom, clipWidthCss, pyramidRev)
      : [];
  }, [meta, range, origin, zoom, clipWidthCss, pyramidRev, showSilence]);

  return (
    <div
      data-testid={timelineTestIds.waveform}
      className="clip-waveform"
      aria-hidden
      ref={layerRef}
    >
      {tiles.map(({ k, rect }) => (
        <canvas
          key={k}
          data-testid={timelineTestIds.waveformTile}
          className="clip-waveform-tile"
          width={rect.sw}
          height={heightDev}
          style={{ left: rect.left, width: rect.width }}
          ref={tileRefFor(k)}
        />
      ))}
      {quiet.map((band) => (
        <span
          key={`q-${band.startSec}-${band.endSec}`}
          className="clip-waveform-quiet"
          style={{
            left: (band.startSec - mediaStartSec) * zoom,
            width: Math.max(1, (band.endSec - band.startSec) * zoom),
          }}
        />
      ))}
    </div>
  );
}

function useInLaneTileRange(
  env: LaneWaveformEnv,
  dprReal: number,
  props: Props,
): string {
  const { viewport, mediaStartSec, clipLeftCss, clipWidthCss, zoom } = props;
  const origin = tileOrigin({
    clipLeftCss,
    mediaStartSec,
    zoom,
    dprReal,
  });
  return useSyncExternalStore(
    env.subscribeViewport,
    () => {
      const vp = env.getViewport();
      const r = visibleTileRange({
        origin,
        clipLeftCss,
        clipWidthCss,
        scrollLeft: viewport?.scrollLeft ?? vp.scrollLeft,
        viewportWidth: viewport?.width ?? vp.viewportWidth,
      });
      return r ? `${r[0]}:${r[1]}` : "";
    },
    () => "",
  );
}

function WaveformLayerInLaneCore(
  props: Props & {
    env: LaneWaveformEnv;
    shared: SharedWaveformEnv;
    held: HeldReady;
  },
) {
  const { env, shared, held, mediaRef, kind, ...rest } = props;
  const range = useInLaneTileRange(env, shared.dprReal, props);
  return (
    <WaveformLayerCore
      {...rest}
      mediaRef={mediaRef}
      kind={kind}
      shared={shared}
      held={held}
      range={range}
      subscribeRaster={env.subscribeRaster}
    />
  );
}

function renderInLaneLayer(
  props: Props & { env: LaneWaveformEnv },
  shared: SharedWaveformEnv,
  held: HeldReady | null,
) {
  if (!held) {
    return (
      <div
        data-testid={timelineTestIds.waveform}
        className="clip-waveform"
        aria-hidden
        ref={shared.layerRef}
      />
    );
  }
  return <WaveformLayerInLaneCore {...props} shared={shared} held={held} />;
}

function WaveformLayerInLaneBridged(props: Props & { env: LaneWaveformEnv }) {
  const { env, mediaRef, kind, colorVar } = props;
  const shared = env.getSharedEnv(colorVar);
  const subscribeStatus = useCallback(
    (listener: () => void) => env.subscribeStatus(kind, mediaRef, listener),
    [env, kind, mediaRef],
  );
  const liveHeld = useSyncExternalStore(
    subscribeStatus,
    () => env.getHeldStatus(kind, mediaRef),
    () => null,
  );
  const heldRef = useRef<HeldReady | null>(null);
  const held =
    liveHeld ??
    (heldRef.current && heldRef.current.projectPath === shared.projectPath
      ? heldRef.current
      : null);
  heldRef.current = liveHeld ?? held;
  return renderInLaneLayer(props, shared, held);
}

function WaveformLayerInLaneUnbridged(props: Props & { env: LaneWaveformEnv }) {
  const { env, mediaRef, kind, colorVar } = props;
  const shared = env.getSharedEnv(colorVar);
  const held = useHeldReady(
    shared.projectPath,
    mediaRef,
    useWaveformStatus(shared.projectPath, kind, mediaRef),
  );
  return renderInLaneLayer(props, shared, held);
}

function WaveformLayerStandalone(props: Props) {
  const shared = useStandaloneSharedWaveformEnv(props.colorVar);
  const held = useHeldReady(
    shared.projectPath,
    props.mediaRef,
    useWaveformStatus(shared.projectPath, props.kind, props.mediaRef),
  );
  const origin = tileOrigin({
    clipLeftCss: props.clipLeftCss,
    mediaStartSec: props.mediaStartSec,
    zoom: props.zoom,
    dprReal: shared.dprReal,
  });
  const range = useDawStore(
    useCallback(
      (s: { scrollLeft: number; timelineViewportWidth: number }) => {
        const r = visibleTileRange({
          origin,
          clipLeftCss: props.clipLeftCss,
          clipWidthCss: props.clipWidthCss,
          scrollLeft: props.viewport?.scrollLeft ?? s.scrollLeft,
          viewportWidth: props.viewport?.width ?? s.timelineViewportWidth,
        });
        return r ? `${r[0]}:${r[1]}` : "";
      },
      [origin, props.clipLeftCss, props.clipWidthCss, props.viewport],
    ),
  );
  return (
    <WaveformLayerCore {...props} shared={shared} held={held} range={range} />
  );
}

function WaveformLayerView(props: Props) {
  const laneEnv = useLaneWaveformEnv();
  if (props.clipWidthCss < (props.minWidthCss ?? MIN_CLIP_CSS_PX)) {
    return null;
  }
  if (!laneEnv) return <WaveformLayerStandalone {...props} />;
  return laneEnv.usesBridgedStatus ? (
    <WaveformLayerInLaneBridged {...props} env={laneEnv} />
  ) : (
    <WaveformLayerInLaneUnbridged {...props} env={laneEnv} />
  );
}

/** Re-renders only for its own primitive props, status, style and tile range. */
export const WaveformLayer = memo(WaveformLayerView);
