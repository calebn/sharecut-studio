import { type CSSProperties, useCallback, useSyncExternalStore } from "react";
import { useDawStore } from "../state/dawStore";
import { Pill } from "../ui";
import type { AspectRatio } from "../video/compositorLayout";
import {
  type MonitorOverlayPreviewBundle,
  planActiveMonitorOverlays,
} from "../video/monitorOverlays";
import type { ActiveOverlayLayer } from "../video/videoOverlaysModel";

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

export type VideoMonitorOverlayLayersProps = {
  readonly bundle: MonitorOverlayPreviewBundle;
  readonly playheadSec: number;
  readonly aspectRatio: AspectRatio;
  readonly canvasWidth?: number;
  readonly canvasHeight?: number;
};

/** Renders active lower-third and media overlay layers over `.video-monitor-stage`. */
export function VideoMonitorOverlayLayers({
  bundle,
  playheadSec,
  aspectRatio,
  canvasWidth,
  canvasHeight,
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
        const { overlay } = layer;
        const style = overlayLayerStyle(
          layer,
          plan.canvasWidth,
          plan.canvasHeight,
        );

        if (overlay.content.kind === "lower_third") {
          return (
            <div
              key={overlay.overlayId}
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

        const kindLabel = overlay.kind === "broll" ? "B-Roll" : "Still";
        const mediaLabel = ownMediaLabel(
          bundle.mediaLabels,
          overlay.content.assetId,
        );

        return (
          <div
            key={overlay.overlayId}
            className="video-monitor-overlay-layer video-monitor-overlay-layer--media"
            data-overlay-id={overlay.overlayId}
            data-overlay-kind={overlay.kind}
            data-fit={overlay.content.fitMode}
            style={style}
          >
            <div className="video-monitor-overlay-media-card">
              <Pill tone="neutral">{kindLabel}</Pill>
              <span className="video-monitor-overlay-media-label">
                {mediaLabel}
              </span>
            </div>
          </div>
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
        useDawStore.getState().playheadSec,
        canvasWidth,
        canvasHeight,
      ),
    [aspectRatio, bundle, canvasHeight, canvasWidth],
  );
  useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const playheadSec = useDawStore.getState().playheadSec;
  return <VideoMonitorOverlayLayers {...props} playheadSec={playheadSec} />;
}

/**
 * Leaf wrapper that isolates `playheadSec` store subscriptions inside the
 * overlay layer so playhead ticks never re-render camera video slots or strip.
 */
export function ConnectedVideoMonitorOverlayLayers({
  explicitPlayheadSec,
  ...rest
}: Omit<VideoMonitorOverlayLayersProps, "playheadSec"> & {
  readonly explicitPlayheadSec?: number;
}) {
  if (explicitPlayheadSec !== undefined) {
    return (
      <VideoMonitorOverlayLayers {...rest} playheadSec={explicitPlayheadSec} />
    );
  }
  return <LivePlayheadOverlayLayers {...rest} />;
}
