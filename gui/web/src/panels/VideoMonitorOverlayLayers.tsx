import {
  type ComponentProps,
  type CSSProperties,
  type ReactNode,
  useCallback,
  useSyncExternalStore,
} from "react";
import { drawOverlayPicture } from "../api";
import { useClipPreviews } from "../hooks/useClipPreviews";
import {
  type DrawOverlay,
  type OverlayPictureItem,
  type OverlayPictures,
  useOverlayPictures,
} from "../hooks/useOverlayPictures";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { Pill } from "../ui";
import type { AspectRatio } from "../video/compositorLayout";
import type { DrawnPictures } from "../video/drawnPictures";
import {
  DEFAULT_MONITOR_OVERLAY_CANVAS,
  type MonitorOverlayPreviewBundle,
  planActiveMonitorOverlays,
} from "../video/monitorOverlays";
import { type OverlayClips, overlayClipFit } from "../video/overlayClips";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import type {
  ActiveOverlayLayer,
  VideoOverlay,
} from "../video/videoOverlaysModel";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

const FAILED = "failed";
const NO_CLIPS: OverlayClips = {};

function overlayLayerStyle(
  layer: ActiveOverlayLayer,
  canvasWidth: number,
  canvasHeight: number,
): CSSProperties {
  const w = Math.max(1, canvasWidth);
  const h = Math.max(1, canvasHeight);
  return {
    "--ov-left": `${((layer.rect.x / w) * 100).toFixed(4)}%`,
    "--ov-top": `${((layer.rect.y / h) * 100).toFixed(4)}%`,
    "--ov-width": `${((layer.rect.width / w) * 100).toFixed(4)}%`,
    "--ov-height": `${((layer.rect.height / h) * 100).toFixed(4)}%`,
    "--ov-opacity": layer.alpha.toFixed(4),
    "--ov-z": String(layer.zIndex),
  } as CSSProperties;
}

function ownMediaLabel(
  mediaLabels: Readonly<Record<string, string>>,
  assetId: string,
): string {
  return Object.hasOwn(mediaLabels, assetId)
    ? (mediaLabels[assetId] ?? assetId)
    : assetId;
}

/** What stands for an overlay whose picture the host can't draw. */
function OverlayCard({
  layer,
  style,
  mediaLabels,
}: {
  readonly layer: ActiveOverlayLayer;
  readonly style: CSSProperties;
  readonly mediaLabels: Readonly<Record<string, string>>;
}) {
  const { overlay } = layer;
  if (overlay.content.kind === "lower_third") {
    return (
      <div
        className="video-monitor-overlay-layer video-monitor-overlay-layer--lower-third"
        data-overlay-id={overlay.overlayId}
        data-overlay-kind="lower_third"
        data-alignment={overlay.content.alignment}
        style={style}
      >
        <div className="video-monitor-lower-third">
          <span className="video-monitor-lower-third-name">
            {overlay.content.displayName}
          </span>
          {overlay.content.subtitle ? (
            <span className="video-monitor-lower-third-sub">
              {overlay.content.subtitle}
            </span>
          ) : null}
        </div>
      </div>
    );
  }
  return (
    <div
      className="video-monitor-overlay-layer video-monitor-overlay-layer--media"
      data-overlay-id={overlay.overlayId}
      data-overlay-kind={overlay.kind}
      data-fit={overlay.content.fitMode}
      style={style}
    >
      <div className="video-monitor-overlay-media-card">
        <Pill tone="neutral">
          {overlay.kind === "broll" ? "B-Roll" : "Still"}
        </Pill>
        <span className="video-monitor-overlay-media-label">
          {ownMediaLabel(mediaLabels, overlay.content.assetId)}
        </span>
      </div>
    </div>
  );
}

/** What stands for an overlay that can't be drawn, in place of a card. */
type StandIn = (overlay: VideoOverlay, style: CSSProperties) => ReactNode;

type DrawnOverlayProps = ComponentProps<typeof OverlayCard> & {
  readonly item: OverlayPictureItem;
  readonly pictures: DrawnPictures<OverlayPictureItem>;
  readonly standIn?: StandIn;
};

/**
 * B-roll as it plays. The host's picture of the frame lies over it while paused, and
 * under it until the file has something to show.
 */
function PlayingOverlay({
  children,
  ...drawn
}: DrawnOverlayProps & {
  /** What plays it. */
  readonly children: ReactNode;
}) {
  const { item, layer, pictures, style } = drawn;
  const isPlaying = useDawStore(pictureRuns);
  const exact = useSyncExternalStore(
    pictures.subscribe,
    () => !isPlaying && pictures.ready(item),
  );
  return (
    <div
      className="video-monitor-overlay-clip"
      data-overlay-id={layer.overlay.overlayId}
      data-paused-picture={exact || undefined}
      style={style}
    >
      <DrawnOverlay {...drawn} style={{}} />
      {children}
    </div>
  );
}

/** An overlay as the host draws it for an export: the whole frame, see-through around it. */
function DrawnOverlay({
  layer,
  style,
  mediaLabels,
  item,
  pictures,
  standIn,
}: DrawnOverlayProps) {
  const shown = useSyncExternalStore(
    pictures.subscribe,
    () => pictures.urlOf(item) ?? (pictures.failed(item) ? FAILED : null),
  );
  if (shown === null) return null;
  if (shown === FAILED) {
    return standIn ? (
      standIn(layer.overlay, style)
    ) : (
      <OverlayCard layer={layer} style={style} mediaLabels={mediaLabels} />
    );
  }
  const { overlayId, kind, content } = layer.overlay;
  return (
    <img
      className="video-monitor-overlay-picture"
      data-overlay-id={overlayId}
      data-overlay-kind={kind}
      style={style}
      src={shown}
      alt={
        content.kind === "lower_third"
          ? content.displayName
          : ownMediaLabel(mediaLabels, content.assetId)
      }
    />
  );
}

export type VideoMonitorOverlayLayersProps = {
  readonly bundle: MonitorOverlayPreviewBundle;
  readonly playheadSec: number;
  readonly aspectRatio: AspectRatio;
  readonly canvasWidth?: number;
  readonly canvasHeight?: number;
  /** The overlays as an export draws them; without it, cards stand for them. */
  readonly drawn?: OverlayPictures;
  /** What plays the b-roll *overlayId*, or null when nothing does. */
  readonly playing?: (overlayId: string) => ReactNode;
  readonly standIn?: StandIn;
};

/** Renders active lower-third and media overlay layers over `.video-monitor-stage`. */
export function VideoMonitorOverlayLayers({
  bundle,
  playheadSec,
  aspectRatio,
  canvasWidth,
  canvasHeight,
  drawn,
  playing,
  standIn,
}: VideoMonitorOverlayLayersProps) {
  const plan = planActiveMonitorOverlays({
    bundle,
    playheadSec,
    aspectRatio,
    canvasWidth,
    canvasHeight,
  });

  if (plan.layers.length === 0) {
    return null;
  }

  return (
    <div
      className="video-monitor-overlays"
      data-overlay-count={plan.layers.length}
    >
      {plan.layers.map((layer) => {
        const { overlayId } = layer.overlay;
        const card = {
          layer,
          style: overlayLayerStyle(layer, plan.canvasWidth, plan.canvasHeight),
          mediaLabels: bundle.mediaLabels,
        };
        if (!drawn) return <OverlayCard key={overlayId} {...card} />;
        const item = drawn.onScreen.get(overlayId);
        if (!item) return null;
        const picture = { ...card, item, pictures: drawn.pictures, standIn };
        const player = playing?.(overlayId) ?? null;
        return player !== null ? (
          <PlayingOverlay key={overlayId} {...picture}>
            {player}
          </PlayingOverlay>
        ) : (
          <DrawnOverlay key={overlayId} {...picture} />
        );
      })}
    </div>
  );
}

function noopSubscribe(): () => void {
  return () => undefined;
}

function overlayPlanSignature(
  bundle: MonitorOverlayPreviewBundle,
  aspectRatio: AspectRatio,
  playheadSec: number,
  canvasWidth: number | undefined,
  canvasHeight: number | undefined,
): string {
  const plan = planActiveMonitorOverlays({
    bundle,
    playheadSec,
    aspectRatio,
    canvasWidth,
    canvasHeight,
  });
  if (plan.layers.length === 0) return "";
  return plan.layers
    .map(
      (layer) =>
        `${layer.overlay.overlayId}:${layer.rect.x},${layer.rect.y},${layer.rect.width},${layer.rect.height}:${layer.alpha.toFixed(3)}:${String(layer.zIndex)}`,
    )
    .join("|");
}

function LivePlayheadOverlayLayers(
  props: Omit<VideoMonitorOverlayLayersProps, "playheadSec">,
) {
  const { bundle, aspectRatio, canvasWidth, canvasHeight } = props;
  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      bundle.overlays.length > 0
        ? useDawStore.subscribe(onStoreChange)
        : noopSubscribe(),
    [bundle.overlays.length],
  );
  const getSnapshot = useCallback(
    () =>
      overlayPlanSignature(
        bundle,
        aspectRatio,
        pictureSec(),
        canvasWidth,
        canvasHeight,
      ),
    [aspectRatio, bundle, canvasHeight, canvasWidth],
  );
  useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  return <VideoMonitorOverlayLayers {...props} playheadSec={pictureSec()} />;
}

/**
 * The overlays at the playhead, or at a fixed moment, where nothing plays. A leaf, so that
 * playhead ticks never render the cameras.
 */
export function ShownOverlayLayers({
  playing,
  explicitPlayheadSec,
  ...rest
}: Omit<VideoMonitorOverlayLayersProps, "playheadSec"> & {
  readonly explicitPlayheadSec?: number;
}) {
  return explicitPlayheadSec !== undefined ? (
    <VideoMonitorOverlayLayers {...rest} playheadSec={explicitPlayheadSec} />
  ) : (
    <LivePlayheadOverlayLayers {...rest} playing={playing} />
  );
}

/** The overlays of the show that is open, drawn and played from this computer. */
export function ConnectedVideoMonitorOverlayLayers({
  projectPath,
  reloadEpoch,
  prepare,
  explicitPlayheadSec,
  phone = false,
  ...rest
}: Omit<VideoMonitorOverlayLayersProps, "playheadSec" | "drawn" | "playing"> & {
  readonly projectPath: string;
  readonly reloadEpoch: number;
  /** The monitor's build of previews, which makes those of b-roll too. */
  readonly prepare: VideoPrepareModel;
  readonly explicitPlayheadSec?: number;
  /** Plays b-roll from the smallest files, as a phone does its cameras. */
  readonly phone?: boolean;
}) {
  const { aspectRatio, bundle } = rest;
  const draw = useCallback<DrawOverlay>(
    ({ id, atSec }, signal) =>
      drawOverlayPicture(projectPath, id, aspectRatio, atSec, signal),
    [aspectRatio, projectPath],
  );
  const drawn = useOverlayPictures({
    draw,
    reloadEpoch,
    bundle,
    playheadSec: explicitPlayheadSec,
  });
  // At a fixed moment nothing plays.
  const entries = useClipPreviews({
    projectPath,
    reloadEpoch,
    prepare,
    clips: explicitPlayheadSec === undefined ? bundle.clips : NO_CLIPS,
    phone,
  });
  const playing = (overlayId: string) => {
    const clip = bundle.clips[overlayId];
    const entry = entries.get(overlayId);
    if (!clip || !entry) return null;
    const [width, height] = DEFAULT_MONITOR_OVERLAY_CANVAS[aspectRatio];
    return (
      <VideoMonitorSlotMedia
        entry={entry}
        reloadEpoch={reloadEpoch}
        {...overlayClipFit(clip, aspectRatio, { width, height })}
      />
    );
  };
  return (
    <ShownOverlayLayers
      {...rest}
      drawn={drawn}
      playing={playing}
      explicitPlayheadSec={explicitPlayheadSec}
    />
  );
}
