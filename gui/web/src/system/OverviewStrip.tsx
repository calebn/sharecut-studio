import {
  type KeyboardEvent,
  type MouseEvent,
  memo,
  type ReactNode,
  type RefObject,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useResizeObserver } from "../ui/useResizeObserver";
import { EMPTY_ARR } from "../utils/empty";
import { clamp } from "../utils/math";
import { formatTimeShort, playheadNudgeStepSec } from "../utils/time";
import { bucketPeaks } from "./peakBuckets";
import { playheadSliderTarget } from "./playheadSliderTarget";
import { swallowsDuringDrag, useGrab } from "./useGrab";
import { pointerRatio } from "./wavePointer";

export type OverviewTick = {
  /** 0 to 1 across the episode. */
  at: number;
  kind: "suggestion" | "comment" | "find" | "chapter" | "session";
  current?: boolean;
};

export type OverviewStripProps = {
  /** 16 phone Edit, 32 Review, 48 Project card (static), 64 expanded Player. */
  height: 16 | 32 | 48 | 64;
  /** Peak heights, 0 to 1. A flat line when empty. */
  peaks?: readonly number[];
  playhead?: number;
  viewport?: readonly [number, number];
  selection?: readonly [number, number];
  ticks?: readonly OverviewTick[];
  label: string;
  /** Seeks to a 0 to 1 fraction of the episode. Without it the strip is a picture. */
  onSeek?: (fraction: number) => void;
  /** Brackets a drag: `start` before its first seek, `cancel` after Escape has put the playhead back. */
  onScrub?: (phase: "start" | "cancel") => void;
  /** Episode length in seconds; sizes the arrow-key steps and the slider value. */
  duration?: number;
  /** Optional live playhead hook so the playhead needle & ARIA value update at 60 Hz without re-rendering OverviewStrip. */
  useLivePlayhead?: () => number;
};

const PAGE_STEP_SEC = 10;

function peakBars(peaks: readonly number[]): ReactNode {
  if (peaks.length === 0)
    return (
      <rect
        className="sys-overview-peak"
        x={0}
        y={0.48}
        width={1}
        height={0.04}
      />
    );
  return peaks.map((peak, index) => (
    <rect
      // biome-ignore lint/suspicious/noArrayIndexKey: fixed order
      key={index}
      className="sys-overview-peak"
      x={index + 0.15}
      y={(1 - peak) / 2}
      width={0.7}
      height={Math.max(peak, 0.04)}
    />
  ));
}

/** Comments as dots over the strip, every other tick as a line in the drawing. */
function tickMarks(
  ticks: readonly OverviewTick[],
  count: number,
): { lines: ReactNode[]; dots: ReactNode[] } {
  const lines: ReactNode[] = [];
  const dots: ReactNode[] = [];
  for (const tick of ticks) {
    const key = `${tick.kind}-${tick.at}-${tick.current ? "now" : ""}`;
    if (tick.kind === "comment")
      dots.push(
        <span
          key={key}
          className={`sys-overview-dot${tick.current ? " is-current" : ""}`}
          style={{ insetInlineStart: `${tick.at * 100}%` }}
        />,
      );
    else
      lines.push(
        <line
          key={key}
          className={`sys-overview-tick sys-overview-tick--${tick.kind}${tick.current ? " is-current" : ""}`}
          x1={tick.at * count}
          x2={tick.at * count}
          y1={0}
          y2={1}
          vectorEffect="non-scaling-stroke"
        />,
      );
  }
  return { lines, dots };
}

type OverviewMarksProps = {
  count: number;
  drawn: readonly number[];
  ticks: readonly OverviewTick[];
  selectionStart: number | undefined;
  selectionEnd: number | undefined;
};

/** Static SVG bars, selection, and tick marks; skipped completely when only the playhead moves. */
const OverviewMarks = memo(function OverviewMarks({
  count,
  drawn,
  ticks,
  selectionStart,
  selectionEnd,
}: OverviewMarksProps) {
  const bars = useMemo(() => peakBars(drawn), [drawn]);
  const { lines, dots } = useMemo(
    () => tickMarks(ticks, count),
    [ticks, count],
  );
  return (
    <>
      <svg
        viewBox={`0 0 ${count} 1`}
        preserveAspectRatio="none"
        aria-hidden="true"
        focusable="false"
      >
        {selectionStart !== undefined && selectionEnd !== undefined ? (
          <rect
            className="sys-overview-selection"
            x={selectionStart * count}
            y={0}
            width={(selectionEnd - selectionStart) * count}
            height={1}
          />
        ) : null}
        {bars}
        {lines}
      </svg>
      {dots}
    </>
  );
});

function syncSliderAria(
  el: HTMLDivElement | null,
  seekable: boolean,
  playheadSec: number,
  duration: number,
): void {
  if (!el) return;
  if (!seekable) {
    el.removeAttribute("aria-valuenow");
    el.removeAttribute("aria-valuetext");
    return;
  }
  const fraction = duration > 0 ? clamp(playheadSec / duration, 0, 1) : 0;
  const seconds = Math.round(fraction * duration);
  el.setAttribute("aria-valuenow", String(seconds));
  el.setAttribute(
    "aria-valuetext",
    `${formatTimeShort(seconds)} of ${formatTimeShort(duration)}`,
  );
}

const OverviewLivePlayhead = memo(function OverviewLivePlayhead({
  useLivePlayhead,
  duration,
  sliderRef,
  seekable,
  liveSecRef,
}: {
  useLivePlayhead: () => number;
  duration: number;
  sliderRef: RefObject<HTMLDivElement | null>;
  seekable: boolean;
  liveSecRef: RefObject<number>;
}) {
  const playheadSec = useLivePlayhead();
  const fraction = duration > 0 ? clamp(playheadSec / duration, 0, 1) : 0;
  useLayoutEffect(() => {
    liveSecRef.current = playheadSec;
    syncSliderAria(sliderRef.current, seekable, playheadSec, duration);
  }, [liveSecRef, playheadSec, sliderRef, seekable, duration]);
  return (
    <span
      className="sys-overview-playhead"
      style={{ insetInlineStart: `${fraction * 100}%` }}
    />
  );
});

/**
 * A whole-episode miniature. With `onSeek` it is a slider: a click or a drag
 * seeks, Escape puts a drag back, the arrows step by seconds.
 * Comments are dots, every other tick is a line.
 */
export const OverviewStrip = memo(function OverviewStrip({
  height,
  peaks = EMPTY_ARR,
  playhead,
  viewport,
  selection,
  ticks = EMPTY_ARR,
  label,
  onSeek,
  onScrub,
  duration = 0,
  useLivePlayhead,
}: OverviewStripProps) {
  const root = useRef<HTMLDivElement>(null);
  const dragFrom = useRef(0);
  const liveSecRef = useRef(0);
  const currentPlayhead = () =>
    useLivePlayhead
      ? duration > 0
        ? clamp(liveSecRef.current / duration, 0, 1)
        : 0
      : (playhead ?? 0);
  const grab = useGrab<"scrub">({
    canGrab: () => onSeek !== undefined,
    coalesceMoves: () => true,
    captureOnStart: () => root.current,
    onStart: () => {
      dragFrom.current = currentPlayhead();
      onScrub?.("start");
      return true;
    },
    onMove: (_, move) => onSeek?.(pointerRatio(root.current, move.clientX)),
    onEnd: (_, committed) => {
      if (committed) return;
      onSeek?.(dragFrom.current);
      onScrub?.("cancel");
    },
  });
  // At most one bar per pixel; every column until first measured.
  const [widthPx, setWidthPx] = useState(0);
  useResizeObserver(root, (entries) => {
    const box = entries[entries.length - 1]?.contentRect;
    if (box) setWidthPx(Math.round(box.width));
  });
  const drawn = useMemo(
    () => (widthPx > 0 ? bucketPeaks(peaks, widthPx) : peaks),
    [peaks, widthPx],
  );
  const count = Math.max(drawn.length, 1);
  const click = (event: MouseEvent<HTMLElement>) => {
    if (grab.consumeClick(event)) return;
    onSeek?.(pointerRatio(root.current, event.clientX));
  };
  const key = (event: KeyboardEvent<HTMLElement>) => {
    if (!onSeek || duration <= 0) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (grab.dragging() && swallowsDuringDrag(event)) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    const target = playheadSliderTarget(
      event.key,
      currentPlayhead(),
      1,
      playheadNudgeStepSec(event.shiftKey) / duration,
      PAGE_STEP_SEC / duration,
    );
    if (target === null) return;
    event.preventDefault();
    event.stopPropagation();
    if (!grab.dragging()) onSeek(target);
  };
  const seconds = Math.round(clamp(playhead ?? 0, 0, 1) * duration);
  const seekable = onSeek !== undefined && duration > 0;
  useLayoutEffect(() => {
    if (!useLivePlayhead) {
      if (!seekable) syncSliderAria(root.current, false, 0, 0);
      return;
    }
    syncSliderAria(root.current, seekable, liveSecRef.current, duration);
  }, [useLivePlayhead, seekable, duration]);
  const seekProps = seekable
    ? {
        role: "slider",
        tabIndex: 0,
        "aria-orientation": "horizontal" as const,
        "aria-valuemin": 0,
        "aria-valuemax": Math.round(duration),
        ...(useLivePlayhead
          ? {}
          : {
              "aria-valuenow": seconds,
              "aria-valuetext": `${formatTimeShort(seconds)} of ${formatTimeShort(duration)}`,
            }),
        onClick: click,
        onKeyDown: key,
        ...grab.handlers("scrub"),
      }
    : { role: "img" };
  return (
    <div
      ref={root}
      className={`sys-overview sys-overview--${height}${seekable ? " sys-overview--seek" : ""}`}
      aria-label={label}
      {...seekProps}
    >
      <div className="sys-overview-face">
        <OverviewMarks
          count={count}
          drawn={drawn}
          ticks={ticks}
          selectionStart={selection?.[0]}
          selectionEnd={selection?.[1]}
        />
        {viewport ? (
          <span
            className="sys-overview-viewport"
            style={{
              insetInlineStart: `${viewport[0] * 100}%`,
              inlineSize: `${(viewport[1] - viewport[0]) * 100}%`,
            }}
          />
        ) : null}
        {useLivePlayhead ? (
          <OverviewLivePlayhead
            useLivePlayhead={useLivePlayhead}
            duration={duration}
            sliderRef={root}
            seekable={seekable}
            liveSecRef={liveSecRef}
          />
        ) : playhead === undefined ? null : (
          <span
            className="sys-overview-playhead"
            style={{ insetInlineStart: `${playhead * 100}%` }}
          />
        )}
      </div>
    </div>
  );
});
