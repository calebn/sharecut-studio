import {
  type ChangeEvent,
  type CSSProperties,
  type PointerEvent,
  useMemo,
  useState,
} from "react";
import type { VideoManifestResponse } from "../api/videoMonitor";
import { Pill } from "../ui";
import { formatTimecodeCompact, formatTimeShort } from "../utils/time";
import {
  buildCameraFilmstrip,
  type FilmstripTrackModel,
  filmstripTileAtSec,
  type ResolvedFilmstripTile,
  scrubSecFromRatio,
} from "../video/filmstripSprites";

export type VideoFilmstripBarProps = {
  readonly cameraId: string | null;
  readonly cameraLabel: string;
  readonly manifest: VideoManifestResponse | null;
  readonly initialSec?: number;
  readonly getInitialSec?: () => number;
  readonly onSeek: (sec: number) => void;
  readonly resolveSpriteUrl?: (
    safeAssetKey: string,
    sheetIndex: number,
  ) => string | null;
};

type ScrubState = {
  readonly cameraKey: string;
  readonly sec: number;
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

function computeStepSec(durationSec: number): number {
  if (!Number.isFinite(durationSec) || durationSec <= 0) return 1;
  return durationSec < 10 ? 0.25 : 1;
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

function frameBadgeText(
  track: FilmstripTrackModel,
  tile: ResolvedFilmstripTile | null,
): string | null {
  if (!tile) return null;
  if (!tile.hasSpriteSheet) {
    return `Frame #${tile.spriteIndex + 1} (pending sprite)`;
  }
  if (track.missingSheetCount > 0) {
    return `Sheet #${tile.sheetIndex} · Frame #${tile.spriteIndex + 1}`;
  }
  return `Sheet #${tile.sheetIndex} · Frame #${tile.spriteIndex + 1}`;
}

export function VideoFilmstripBar({
  cameraId,
  cameraLabel,
  manifest,
  initialSec = 0,
  getInitialSec,
  onSeek,
  resolveSpriteUrl,
}: VideoFilmstripBarProps) {
  const track = useMemo(
    () =>
      buildCameraFilmstrip({
        manifest,
        resolveSpriteUrl,
      }),
    [manifest, resolveSpriteUrl],
  );

  const cameraKey = cameraId ?? "__none__";
  const [scrubState, setScrubState] = useState<ScrubState>(() => ({
    cameraKey,
    sec: clampSec(
      getInitialSec ? getInitialSec() : initialSec,
      track.durationSec,
    ),
  }));
  const [hoverSec, setHoverSec] = useState<number | null>(null);

  const baselineSec =
    scrubState.cameraKey === cameraKey
      ? clampSec(scrubState.sec, track.durationSec)
      : clampSec(
          getInitialSec ? getInitialSec() : initialSec,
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
  const stepSec = computeStepSec(track.durationSec);
  const currentCode = formatTimecodeCompact(displaySec, track.durationSec);
  const durationCode = formatTimecodeCompact(
    track.durationSec,
    track.durationSec,
  );
  const frameBadge = frameBadgeText(track, activeTile);

  const commitSeek = (nextSec: number) => {
    const clamped = clampSec(nextSec, track.durationSec);
    setScrubState({ cameraKey, sec: clamped });
    onSeek(clamped);
  };

  const handleRangeChange = (event: ChangeEvent<HTMLInputElement>) => {
    const parsed = Number(event.currentTarget.value);
    if (!Number.isFinite(parsed)) return;
    setHoverSec(null);
    commitSeek(parsed);
  };

  const handlePointerDown = (event: PointerEvent<HTMLInputElement>) => {
    if (event.button !== 0 && event.pointerType === "mouse") return;
    const sec = pointerSecFromEvent(event, track.durationSec);
    if (sec === null) return;
    setHoverSec(sec);
    commitSeek(sec);
  };

  const handlePointerMove = (event: PointerEvent<HTMLInputElement>) => {
    const sec = pointerSecFromEvent(event, track.durationSec);
    if (sec === null) return;
    setHoverSec(sec);
    if ((event.buttons & 1) === 1) {
      commitSeek(sec);
    }
  };

  const clearHover = () => {
    setHoverSec(null);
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
          step={stepSec}
          value={baselineSec}
          aria-label={`Scrub ${cameraLabel} filmstrip`}
          aria-valuetext={`${currentCode} of ${durationCode}`}
          onChange={handleRangeChange}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerLeave={clearHover}
          onPointerCancel={clearHover}
        />
      </div>
    </div>
  );
}
