import {
  type CSSProperties,
  type MouseEvent,
  memo,
  useMemo,
  useRef,
} from "react";
import { runPointerCommand } from "../commands/pointer";
import { useNextOverlayId } from "../hooks/useVideoProgram";
import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { Clip } from "../system/Clip";
import type {
  ProgramOverlayView,
  ProgramView,
} from "../types/project.generated";
import { formatTime } from "../utils/time";
import { clientXToTimelineSec } from "../utils/timelinePointer";
import { useStableCallback } from "../utils/useStableCallback";
import { overlayKindLabel } from "../video/videoOverlaysModel";
import {
  overlayLines,
  overlayRowsOf,
  overlayTrimLimits,
  sharingRow,
} from "./overlayGeometry";
import { seekOnTimeline, selectOnTimeline } from "./selectOnTimeline";
import { useHoldTimelineMetrics } from "./timelineMetrics";
import { useLaneViewportWindow } from "./useLaneViewportWindow";
import { useOverlayDrag } from "./useOverlayDrag";

/** Indexes of the presence colours the audio lanes don't use. */
const COLOR_OF = { broll: 3, still: 6, lower_third: 7 } as const;

type OverlayLaneProps = {
  readonly width: number;
  readonly pxPerSec: number;
  readonly endSec: number;
};

/**
 * The second press of a double-tap inspects what the first one selected, which may have moved
 * the show, and with it another overlay or none, under the finger.
 */
function inspectSecondPress(event: MouseEvent): void {
  const { selection } = useDawStore.getState();
  if (event.detail !== 2 || selection?.kind !== "overlay") return;
  event.stopPropagation();
  runPointerCommand("edit.inspect", { open: true });
}

function OverlayLaneRow({
  projectPath,
  program,
  width,
  pxPerSec,
  endSec,
}: OverlayLaneProps & {
  readonly projectPath: string;
  readonly program: ProgramView;
}) {
  const { overlays } = program;
  const selectedId = useDawStore((s) =>
    s.selection?.kind === "overlay" ? s.selection.id : null,
  );
  const { gesture, drawn, dragged, intents } = useOverlayDrag(
    projectPath,
    program,
    pxPerSec,
    endSec,
  );
  useHoldTimelineMetrics(gesture !== null);
  const window = useLaneViewportWindow(true, width);
  const rows = useMemo(() => overlayRowsOf(overlays), [overlays]);
  const inView = drawn.filter(
    ({ start, end }) =>
      !window ||
      (end * pxPerSec >= window.leftPx && start * pxPerSec <= window.rightPx),
  );
  // The action bar points at the selected one, also off the screen.
  const shown = drawn.filter(
    (overlay) =>
      overlay.id === gesture?.origin.id ||
      overlay.id === selectedId ||
      inView.includes(overlay),
  );
  const onSelect = useStableCallback((id: string) => {
    selectOnTimeline({ kind: "overlay", id });
    const overlay = overlays.find((item) => item.id === id);
    const { playheadSec } = useDawStore.getState();
    if (
      overlay &&
      !(overlay.start <= playheadSec && playheadSec < overlay.end)
    ) {
      seekOnTimeline(overlay.start);
    }
  });
  const lineShare = 100 / rows.length;
  // One Tab stop: the overlay at the playhead or the next, the selected one before others.
  const nextId = useNextOverlayId(selectedId);
  const tabStopId = (inView.find(({ id }) => id === nextId) ?? inView[0])?.id;
  const lane = useRef<HTMLDivElement>(null);
  /** Up and Down go to the overlay of the next row that is nearest in time. */
  const onLaneStep = useStableCallback((id: string, direction: -1 | 1) => {
    const from = shown.find((overlay) => overlay.id === id);
    if (!from) return;
    const row = rows[rows.indexOf(from.row) + direction];
    const nearest = inView
      .filter((overlay) => overlay.row === row)
      .toSorted(
        (a, b) =>
          Math.abs(a.start - from.start) - Math.abs(b.start - from.start),
      )[0];
    if (!nearest) return;
    lane.current
      ?.querySelector<HTMLElement>(
        `[data-clip-id="${CSS.escape(nearest.id)}"] .sys-clip-body`,
      )
      ?.focus();
  });
  /** What the trim handles tell a screen reader they can reach. */
  const roomOf = (overlay: ProgramOverlayView) => {
    const others = sharingRow(drawn, overlay);
    const limits = overlayTrimLimits({ origin: overlay, others, endSec });
    return {
      before: Math.max(0, overlay.start - limits.start),
      after: Math.max(0, limits.end - overlay.end),
    };
  };
  const readout =
    gesture &&
    (gesture.grip === "trim-out" ? gesture.now.end : gesture.now.start);

  return (
    <div
      ref={lane}
      className="overlay-lane"
      style={{ width }}
      data-lines={overlayLines(overlays)}
      role="group"
      aria-label="Overlays"
      onClickCapture={(event) => {
        // A drag right after a press ends in a click that counts as the second.
        if (!dragged.current) inspectSecondPress(event);
        dragged.current = false;
      }}
    >
      {/* Position-based seek underlay, as the row of camera shots has. */}
      <div
        className="shot-lane-seek"
        role="presentation"
        onClick={({ clientX, currentTarget }) => {
          const { scrollLeft } = useDawStore.getState();
          seekOnTimeline(
            clientXToTimelineSec(
              clientX,
              currentTarget,
              scrollLeft,
              pxPerSec,
              endSec,
            ),
          );
          selectOnTimeline(null);
        }}
      />
      {shown.map((overlay) => {
        const { id, kind, label, start, end, row } = overlay;
        return (
          <div
            key={id}
            className="overlay-lane-item"
            role="presentation"
            style={
              {
                left: start * pxPerSec,
                top: `${rows.indexOf(row) * lineShare}%`,
                height: `${lineShare}%`,
              } as CSSProperties
            }
          >
            <Clip
              id={id}
              name={`${overlayKindLabel(kind)}: ${label}`}
              colorIndex={COLOR_OF[kind]}
              start={start}
              duration={end - start}
              pxPerSecond={pxPerSec}
              slim
              selected={id === selectedId}
              dragging={gesture?.origin.id === id ? gesture.grip : null}
              room={roomOf(overlay)}
              tabIndex={id === tabStopId ? 0 : -1}
              onSelect={onSelect}
              onLaneStep={onLaneStep}
              onDragStart={intents.onDragStart}
              onDrag={intents.onDrag}
              onDragEnd={intents.onDragEnd}
              onNudge={intents.onNudge}
              onNudgeEnd={intents.onNudgeEnd}
            />
          </div>
        );
      })}
      {readout === null ? null : (
        <span
          className="overlay-lane-time"
          aria-hidden="true"
          style={{ left: readout * pxPerSec }}
        >
          {formatTime(readout)}
        </span>
      )}
    </div>
  );
}

/**
 * The show's pictures, b-roll and name titles under its camera shots in Edit. A press selects
 * one, a drag moves it and its edges trim it, each one undo step.
 */
export const OverlayLane = memo(function OverlayLane(props: OverlayLaneProps) {
  const projectPath = useHostVideoProjectPath();
  const program = useDaw((s) => s.project?.video);
  return projectPath !== null && program && program.overlays.length > 0 ? (
    <OverlayLaneRow
      key={projectPath}
      projectPath={projectPath}
      program={program}
      {...props}
    />
  ) : null;
});
