import {
  type ComponentProps,
  type CSSProperties,
  useCallback,
  useMemo,
  useSyncExternalStore,
} from "react";
import { useClipPreviews } from "../hooks/useClipPreviews";
import {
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
  type MonitorOverlayPreviewBundle,
  planActiveMonitorOverlays,
} from "../video/monitorOverlays";
import type { MonitorSlotMediaInput } from "../video/monitorSlotMedia";
import {
  type OverlayClip,
  type OverlayClips,
  overlayClipCrop,
} from "../video/overlayClips";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import type { ActiveOverlayLayer } from "../video/videoOverlaysModel";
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

type DrawnOverlayProps = ComponentProps<typeof OverlayCard> & {
  readonly item: OverlayPictureItem;
  readonly pictures: DrawnPictures<OverlayPictureItem>;
};

/**
 * B-roll as it plays. The host's picture of the frame lies over it while paused, and
 * under it until the file has something to show.
 */
function PlayingOverlay({
  clip,
  entry,
  canvas,
  aspectRatio,
  reloadEpoch,
  ...drawn
}: DrawnOverlayProps & {
  readonly clip: OverlayClip;
  readonly entry: MonitorSlotMediaInput;
  readonly canvas: { readonly width: number; readonly height: number };
  readonly aspectRatio: AspectRatio;
  readonly reloadEpoch: number;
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
      <VideoMonitorSlotMedia
        entry={entry}
        fit="cover"
        reloadEpoch={reloadEpoch}
        {...overlayClipCrop(clip, aspectRatio, canvas)}
      />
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
}: DrawnOverlayProps) {
  const shown = useSyncExternalStore(
    pictures.subscribe,
    () => pictures.urlOf(item) ?? (pictures.failed(item) ? FAILED : null),
  );
  if (shown === null) return null;
  if (shown === FAILED) {
    return (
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
  /** What plays the b-roll that follows the playhead. */
  readonly playing?: {
    readonly entries: ReadonlyMap<string, MonitorSlotMediaInput>;
    readonly reloadEpoch: number;
  };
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
        const picture = { ...card, item, pictures: drawn.pictures };
        const clip = bundle.clips[overlayId];
        const entry = playing?.entries.get(overlayId);
        return playing && clip && entry ? (
          <PlayingOverlay
            key={overlayId}
            {...picture}
            clip={clip}
            entry={entry}
            canvas={{ width: plan.canvasWidth, height: plan.canvasHeight }}
            aspectRatio={aspectRatio}
            reloadEpoch={playing.reloadEpoch}
          />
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
 * Leaf wrapper that isolates `playheadSec` store subscriptions inside the
 * overlay layer so playhead ticks never re-render camera video slots or strip.
 */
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
  const drawn = useOverlayPictures({
    projectPath,
    reloadEpoch,
    aspect: rest.aspectRatio,
    bundle: rest.bundle,
    playheadSec: explicitPlayheadSec,
  });
  // At a fixed moment nothing plays.
  const entries = useClipPreviews({
    projectPath,
    reloadEpoch,
    prepare,
    clips: explicitPlayheadSec === undefined ? rest.bundle.clips : NO_CLIPS,
    phone,
  });
  const playing = useMemo(
    () => ({ entries, reloadEpoch }),
    [entries, reloadEpoch],
  );
  if (explicitPlayheadSec !== undefined) {
    return (
      <VideoMonitorOverlayLayers
        {...rest}
        drawn={drawn}
        playheadSec={explicitPlayheadSec}
      />
    );
  }
  return (
    <LivePlayheadOverlayLayers {...rest} drawn={drawn} playing={playing} />
  );
}
