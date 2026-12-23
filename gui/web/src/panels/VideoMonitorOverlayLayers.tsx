import {
  type ComponentProps,
  type CSSProperties,
  useCallback,
  useSyncExternalStore,
} from "react";
import {
  type OverlayPictureItem,
  type OverlayPictures,
  useOverlayPictures,
} from "../hooks/useOverlayPictures";
import { useDawStore } from "../state/dawStore";
import { Pill } from "../ui";
import type { AspectRatio } from "../video/compositorLayout";
import type { DrawnPictures } from "../video/drawnPictures";
import {
  type MonitorOverlayPreviewBundle,
  planActiveMonitorOverlays,
} from "../video/monitorOverlays";
import { pictureSec } from "../video/pictureClock";
import type { ActiveOverlayLayer } from "../video/videoOverlaysModel";

const FAILED = "failed";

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

/** An overlay as the host draws it for an export: the whole frame, see-through around it. */
function DrawnOverlay({
  layer,
  style,
  mediaLabels,
  item,
  pictures,
}: ComponentProps<typeof OverlayCard> & {
  readonly item: OverlayPictureItem;
  readonly pictures: DrawnPictures<OverlayPictureItem>;
}) {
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
};

/** Renders active lower-third and media overlay layers over `.video-monitor-stage`. */
export function VideoMonitorOverlayLayers({
  bundle,
  playheadSec,
  aspectRatio,
  canvasWidth,
  canvasHeight,
  drawn,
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
        return item ? (
          <DrawnOverlay
            key={overlayId}
            {...card}
            item={item}
            pictures={drawn.pictures}
          />
        ) : null;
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
  explicitPlayheadSec,
  ...rest
}: Omit<VideoMonitorOverlayLayersProps, "playheadSec" | "drawn"> & {
  readonly projectPath: string;
  readonly reloadEpoch: number;
  readonly explicitPlayheadSec?: number;
}) {
  const drawn = useOverlayPictures({
    projectPath,
    reloadEpoch,
    aspect: rest.aspectRatio,
    bundle: rest.bundle,
    playheadSec: explicitPlayheadSec,
  });
  if (explicitPlayheadSec !== undefined) {
    return (
      <VideoMonitorOverlayLayers
        {...rest}
        drawn={drawn}
        playheadSec={explicitPlayheadSec}
      />
    );
  }
  return <LivePlayheadOverlayLayers {...rest} drawn={drawn} />;
}
