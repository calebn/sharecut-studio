import {
  type ChangeEvent,
  type CSSProperties,
  type PointerEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { VideoManifestResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import { Pill } from "../ui";
import { formatTimecodeCompact, formatTimeShort } from "../utils/time";
import {
  type CameraTimeline,
  nearestFileSec,
  nearestShowSec,
} from "../video/cameraTimeline";
import {
  buildCameraFilmstrip,
  filmstripTileAtSec,
  type ResolvedFilmstripTile,
  scrubSecFromRatio,
} from "../video/filmstripSprites";

export type VideoFilmstripBarProps = {
  readonly cameraId: string | null;
  readonly cameraLabel: string;
  readonly manifest: VideoManifestResponse | null;
  readonly playheadSec?: number;
  /** Where the show reads this file; the strip then takes and gives show seconds. */
  readonly timeline?: CameraTimeline;
  /** How far the picture runs ahead of the playhead, for lip sync. */
  readonly offsetSec?: number;
  readonly initialSec?: number;
  readonly getInitialSec?: () => number;
  readonly onSeek: (sec: number) => void;
  readonly resolveSpriteUrl?: (
    safeAssetKey: string,
    sheetIndex: number,
  ) => string | null;
};

type ScrubState = {
  readonly readyKey: string;
  readonly sec: number | null;
  readonly dragging: boolean;
  readonly externalSec: number | null;
};

function clampSec(sec: number, durationSec: number): number {
  if (
    !Number.isFinite(sec) ||
    !Number.isFinite(durationSec) ||
    durationSec <= 0
  ) {
    return 0;
  }
  return Math.max(0, Math.min(durationSec, sec));
}

function safeCssUrl(rawUrl: string): string {
  const escaped = rawUrl
    .replaceAll("\\", "%5C")
    .replaceAll('"', "%22")
    .replaceAll("(", "%28")
    .replaceAll(")", "%29");
  return `url("${escaped}")`;
}

function tileStyle(tile: ResolvedFilmstripTile): CSSProperties {
  return {
    "--filmstrip-left": `${tile.leftPct.toFixed(4)}%`,
    "--filmstrip-width": `${tile.widthPct.toFixed(4)}%`,
    "--filmstrip-bg-size-x": `${tile.bgSizeXPct}%`,
    "--filmstrip-bg-size-y": `${tile.bgSizeYPct}%`,
    "--filmstrip-bg-pos-x": `${tile.bgPosXPct}%`,
    "--filmstrip-bg-pos-y": `${tile.bgPosYPct}%`,
    "--filmstrip-sheet-url": tile.sheetUrl ? safeCssUrl(tile.sheetUrl) : "none",
  } as CSSProperties;
}

function playheadVar(sec: number, durationSec: number): CSSProperties {
  const pct =
    durationSec > 0 && Number.isFinite(sec)
      ? Math.max(0, Math.min(100, (sec / durationSec) * 100))
      : 0;
  return {
    "--filmstrip-playhead-left": `${pct.toFixed(4)}%`,
  } as CSSProperties;
}

function pointerSecFromEvent(
  event: PointerEvent<HTMLInputElement>,
  durationSec: number,
): number | null {
  const rect = event.currentTarget.getBoundingClientRect();
  if (!Number.isFinite(rect.width) || rect.width <= 0) {
    return null;
  }
  const ratio = (event.clientX - rect.left) / rect.width;
  return scrubSecFromRatio(ratio, durationSec);
}

function frameBadgeText(tile: ResolvedFilmstripTile | null): string | null {
  if (!tile) return null;
  if (!tile.hasSpriteSheet) {
    return `Frame #${tile.spriteIndex + 1} (pending sprite)`;
  }
  return `Sheet #${tile.sheetIndex} · Frame #${tile.spriteIndex + 1}`;
}

type HeldFile = Pick<
  VideoFilmstripBarProps,
  "cameraId" | "cameraLabel" | "manifest" | "timeline" | "resolveSpriteUrl"
>;

export function VideoFilmstripBar({
  cameraId: shownCameraId,
  cameraLabel: shownCameraLabel,
  manifest: shownManifest,
  playheadSec: showPlayheadSec,
  timeline: shownTimeline,
  offsetSec = 0,
  initialSec = 0,
  getInitialSec,
  onSeek,
  resolveSpriteUrl: resolveShownUrl,
}: VideoFilmstripBarProps) {
  // A drag stays on the file it began on, also when the show moves on to the next.
  const [held, setHeld] = useState<HeldFile | null>(null);
  const { cameraId, cameraLabel, manifest, timeline, resolveSpriteUrl } =
    held ?? {
      cameraId: shownCameraId,
      cameraLabel: shownCameraLabel,
      manifest: shownManifest,
      timeline: shownTimeline,
      resolveSpriteUrl: resolveShownUrl,
    };
  const quickFp = manifest?.quick_fp ?? "";
  const toFileSec = (showSec: number) =>
    timeline
      ? nearestFileSec(timeline, quickFp, Math.max(0, showSec + offsetSec))
      : showSec;
  const playheadSec =
    showPlayheadSec === undefined ? undefined : toFileSec(showPlayheadSec);
  const track = useMemo(
    () =>
      buildCameraFilmstrip({
        manifest,
        resolveSpriteUrl,
      }),
    [manifest, resolveSpriteUrl],
  );

  const readyKey = `${cameraId ?? "__none__"}:${quickFp}:${track.durationSec > 0 ? "ready" : "empty"}`;
  const [scrubState, setScrubState] = useState<ScrubState>(() => ({
    readyKey,
    sec: null,
    dragging: false,
    externalSec: null,
  }));
  const [hoverSec, setHoverSec] = useState<number | null>(null);
  const pointerScrubbingRef = useRef(false);
  const activePointerIdRef = useRef<number | null>(null);

  useEffect(() => {
    pointerScrubbingRef.current = false;
    activePointerIdRef.current = null;
  }, [readyKey]);

  const liveExternalSec =
    playheadSec !== undefined ? clampSec(playheadSec, track.durationSec) : null;
  if (scrubState.readyKey !== readyKey) {
    if (hoverSec !== null) {
      setHoverSec(null);
    }
    setScrubState({
      readyKey,
      sec: null,
      dragging: false,
      externalSec: liveExternalSec,
    });
  } else if (
    liveExternalSec !== null &&
    scrubState.sec !== null &&
    !scrubState.dragging &&
    scrubState.externalSec !== null &&
    Math.abs(liveExternalSec - scrubState.externalSec) > 1e-6
  ) {
    setScrubState({
      readyKey,
      sec: null,
      dragging: false,
      externalSec: liveExternalSec,
    });
  }
  const activeScrubSec =
    scrubState.readyKey === readyKey ? scrubState.sec : null;
  const baselineSec =
    activeScrubSec !== null
      ? clampSec(activeScrubSec, track.durationSec)
      : liveExternalSec !== null
        ? liveExternalSec
        : clampSec(
            toFileSec(getInitialSec ? getInitialSec() : initialSec),
            track.durationSec,
          );

  if (track.durationSec <= 0) {
    return (
      <div
        className="video-filmstrip video-filmstrip--empty"
        role="region"
        aria-label={`${cameraLabel} filmstrip`}
      >
        <span className="video-filmstrip-empty-note">
          Filmstrip timeline unavailable until camera duration is loaded.
        </span>
      </div>
    );
  }

  const displaySec = hoverSec !== null ? hoverSec : baselineSec;
  const activeTile = filmstripTileAtSec(track, displaySec);
  const currentCode = formatTimecodeCompact(displaySec, track.durationSec);
  const durationCode = formatTimecodeCompact(
    track.durationSec,
    track.durationSec,
  );
  const frameBadge = frameBadgeText(activeTile);

  const toShowSec = (fileSec: number, direction = 0) => {
    if (!timeline) return fileSec;
    const showSec = showPlayheadSec ?? getInitialSec?.() ?? initialSec;
    const pictureSec = nearestShowSec(
      timeline,
      quickFp,
      fileSec,
      showSec + offsetSec,
      direction,
    );
    return Math.max(0, pictureSec - offsetSec);
  };

  const commitSeek = (nextSec: number, dragging: boolean) => {
    const clamped = clampSec(nextSec, track.durationSec);
    const showSec = toShowSec(
      clamped,
      dragging ? 0 : Math.sign(clamped - baselineSec),
    );
    setScrubState({
      readyKey,
      // A drag follows the pointer; anything else goes where the show went.
      sec: dragging ? clamped : toFileSec(showSec),
      dragging,
      externalSec: liveExternalSec,
    });
    onSeek(showSec);
  };

  const handleRangeChange = (event: ChangeEvent<HTMLInputElement>) => {
    if (pointerScrubbingRef.current) return;
    const parsed = Number(event.currentTarget.value);
    if (!Number.isFinite(parsed)) return;
    setHoverSec(null);
    commitSeek(parsed, false);
  };

  const handlePointerDown = (event: PointerEvent<HTMLInputElement>) => {
    if (event.button !== 0 && event.pointerType === "mouse") return;
    const pointerId =
      typeof event.pointerId === "number" ? event.pointerId : null;
    if (
      pointerScrubbingRef.current &&
      activePointerIdRef.current !== null &&
      pointerId !== null &&
      activePointerIdRef.current !== pointerId
    ) {
      return;
    }
    const sec = pointerSecFromEvent(event, track.durationSec);
    if (sec === null) return;
    pointerScrubbingRef.current = true;
    activePointerIdRef.current = pointerId;
    setHeld({ cameraId, cameraLabel, manifest, timeline, resolveSpriteUrl });
    try {
      event.currentTarget.setPointerCapture?.(event.pointerId);
    } catch {
      // Synthetic or jsdom pointer events may lack an active browser pointer ID.
    }
    setHoverSec(sec);
    commitSeek(sec, true);
  };

  const handlePointerMove = (event: PointerEvent<HTMLInputElement>) => {
    const pointerId =
      typeof event.pointerId === "number" ? event.pointerId : null;
    if (
      pointerScrubbingRef.current &&
      activePointerIdRef.current !== null &&
      pointerId !== null &&
      activePointerIdRef.current !== pointerId
    ) {
      return;
    }
    const sec = pointerSecFromEvent(event, track.durationSec);
    if (sec === null) return;
    setHoverSec(sec);
    if (pointerScrubbingRef.current) {
      commitSeek(sec, true);
    }
  };

  const endPointerScrub = (event?: PointerEvent<HTMLInputElement>) => {
    const pointerId =
      event && typeof event.pointerId === "number" ? event.pointerId : null;
    if (
      pointerScrubbingRef.current &&
      activePointerIdRef.current !== null &&
      pointerId !== null &&
      activePointerIdRef.current !== pointerId
    ) {
      return;
    }
    const capturedPointerId = activePointerIdRef.current;
    activePointerIdRef.current = null;
    const target = event?.currentTarget;
    if (target && capturedPointerId !== null) {
      try {
        if (target.hasPointerCapture?.(capturedPointerId) ?? true) {
          target.releasePointerCapture?.(capturedPointerId);
        }
      } catch {
        // Ignore release errors when the browser already ended capture.
      }
    }
    setHoverSec(null);
    setHeld(null);
    if (!pointerScrubbingRef.current) return;
    pointerScrubbingRef.current = false;
    setScrubState((prev) =>
      prev.readyKey === readyKey && prev.dragging
        ? {
            ...prev,
            sec: prev.sec === null ? null : toFileSec(toShowSec(prev.sec)),
            dragging: false,
            externalSec: liveExternalSec,
          }
        : prev,
    );
  };

  const clearHover = () => {
    if (!pointerScrubbingRef.current) {
      setHoverSec(null);
    }
  };

  return (
    <div
      className="video-filmstrip"
      role="region"
      aria-label={`${cameraLabel} filmstrip`}
      data-capped={track.capped ? "true" : undefined}
    >
      <div className="video-filmstrip-header">
        <span className="video-filmstrip-title">Filmstrip · {cameraLabel}</span>
        <div className="video-filmstrip-meta">
          {track.spriteSheetCount === 0 ? (
            <Pill tone="warning">Sprites pending</Pill>
          ) : null}
          {track.capped ? (
            <Pill tone="neutral">
              Capped ({formatTimeShort(track.tileStrideSec)} step)
            </Pill>
          ) : null}
          {frameBadge ? (
            <span className="video-filmstrip-frame">{frameBadge}</span>
          ) : null}
          <output className="video-filmstrip-readout" aria-live="off">
            {hoverSec !== null ? `Preview ${currentCode}` : currentCode} /{" "}
            {durationCode}
          </output>
        </div>
      </div>

      <div
        className="video-filmstrip-track"
        style={playheadVar(displaySec, track.durationSec)}
      >
        <div className="video-filmstrip-tiles" aria-hidden="true">
          {track.tiles.map((tile) => (
            <div
              key={`${tile.spriteIndex}-${tile.xPx}`}
              className="video-filmstrip-tile"
              data-has-sheet={tile.hasSpriteSheet ? "true" : "false"}
              data-has-image={tile.sheetUrl ? "true" : "false"}
              data-sheet-index={tile.sheetIndex}
              data-col={tile.col}
              data-row={tile.row}
              style={tileStyle(tile)}
            />
          ))}
        </div>
        <div className="video-filmstrip-playhead" aria-hidden="true" />
        <input
          type="range"
          className="video-filmstrip-range"
          min={0}
          max={track.durationSec}
          step="any"
          value={baselineSec}
          aria-label={`Scrub ${cameraLabel} filmstrip`}
          aria-valuetext={`${currentCode} of ${durationCode}`}
          onChange={handleRangeChange}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={endPointerScrub}
          onLostPointerCapture={endPointerScrub}
          onPointerLeave={clearHover}
          onPointerCancel={endPointerScrub}
        />
      </div>
    </div>
  );
}

function noopSubscribe(): () => void {
  return () => undefined;
}

/** Rounds down, so the strip renders again on the cut and not just before it. */
function quantizedPlayheadTenth(sec: number): number {
  return Number.isFinite(sec) && sec > 0 ? Math.floor(sec * 10 + 1e-6) : 0;
}

function LivePlayheadFilmstripBar(
  props: Omit<VideoFilmstripBarProps, "playheadSec">,
) {
  const hasDuration = (props.manifest?.duration_sec ?? 0) > 0;
  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      hasDuration ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [hasDuration],
  );
  const getSnapshot = useCallback(
    () => quantizedPlayheadTenth(useDawStore.getState().playheadSec),
    [],
  );
  useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const playheadSec = useDawStore.getState().playheadSec;
  return <VideoFilmstripBar {...props} playheadSec={playheadSec} />;
}

/**
 * Leaf wrapper that isolates `playheadSec` store subscriptions inside the
 * filmstrip bar so playhead ticks never re-render VideoMonitor video slots.
 */
export function ConnectedVideoFilmstripBar({
  explicitPlayheadSec,
  ...rest
}: Omit<VideoFilmstripBarProps, "playheadSec"> & {
  readonly explicitPlayheadSec?: number;
}) {
  if (explicitPlayheadSec !== undefined) {
    return <VideoFilmstripBar {...rest} playheadSec={explicitPlayheadSec} />;
  }
  return <LivePlayheadFilmstripBar {...rest} />;
}
