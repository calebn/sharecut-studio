import { type CSSProperties, memo, useMemo, useRef, useState } from "react";
import { runPointerCommand } from "../commands/pointer";
import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Clip,
  type ClipDrag,
  type ClipGrip,
  type ClipHandle,
} from "../system/Clip";
import type {
  ProgramOverlayView,
  ProgramView,
} from "../types/project.generated";
import { formatTime } from "../utils/time";
import { clientXToTimelineSec } from "../utils/timelinePointer";
import { useStableCallback } from "../utils/useStableCallback";
import { editOverlay } from "../video/overlayEdits";
import {
  draggedOverlay,
  overlayDragCommand,
  overlayLines,
  overlayRowsOf,
  type Span,
} from "../video/overlayLane";
import { overlayKindLabel } from "../video/videoOverlaysModel";
import { seekOnTimeline, selectOnTimeline } from "./selectOnTimeline";
import { snapActive, uniqueTicks } from "./snapOverlay";
import { useHoldTimelineMetrics } from "./timelineMetrics";
import { useLaneViewportWindow } from "./useLaneViewportWindow";

/** Indexes of the presence colours the audio lanes don't use. */
const COLOR_OF = { broll: 3, still: 6, lower_third: 7 } as const;

type Held = {
  readonly origin: ProgramOverlayView;
  readonly grip: ClipGrip;
  readonly span: Span;
  /** The overlays when it was sent: newer ones hold the result, or a later edit. */
  readonly sentOver: readonly ProgramOverlayView[] | null;
};

type OverlayLaneProps = {
  readonly width: number;
  readonly pxPerSec: number;
  readonly endSec: number;
};

const sameSpan = (a: Span, b: Span) => a.start === b.start && a.end === b.end;

/** Every edge an overlay can meet: the playhead, the camera switches and the other overlays. */
function snapTicksFor(program: ProgramView, id: string): readonly number[] {
  return uniqueTicks([
    0,
    useDawStore.getState().playheadSec,
    ...program.shots.flatMap(({ start, end }) => [start, end]),
    ...program.overlays
      .filter((overlay) => overlay.id !== id)
      .flatMap(({ start, end }) => [start, end]),
  ]);
}

function useOverlayDrag(
  projectPath: string,
  program: ProgramView,
  pxPerSec: number,
  endSec: number,
) {
  const { overlays } = program;
  const [held, setHeld] = useState<Held | null>(null);
  const heldRef = useRef<Held | null>(null);
  const hold = (next: Held | null) => {
    heldRef.current = next;
    setHeld(next);
  };
  const current = (id: string) => overlays.find((item) => item.id === id);

  const begin = useStableCallback((id: string, grip: ClipGrip): Held | null => {
    const origin = current(id);
    // One edit at a time: the next would start from where this one was.
    if (!origin || heldRef.current?.sentOver === overlays) return null;
    const next = { origin, grip, span: origin, sentOver: null };
    hold(next);
    return next;
  });

  const place = (from: Held, deltaSec: number, snap: boolean) => {
    const { origin, grip } = from;
    const others = overlays.filter(
      ({ id, row }) => row === origin.row && id !== origin.id,
    );
    const ticks = snap ? snapTicksFor(program, origin.id) : [];
    const span = draggedOverlay({
      origin,
      grip,
      deltaSec,
      others,
      endSec,
      ticks,
      pxPerSec,
    });
    hold({ ...from, span });
  };

  const finish = useStableCallback(
    async (_id: string, _grip: ClipGrip, committed: boolean) => {
      const done = heldRef.current;
      if (!done || done.sentOver) return;
      const now = current(done.origin.id);
      const command =
        committed && now && sameSpan(now, done.origin)
          ? overlayDragCommand(done.origin, done.grip, done.span)
          : null;
      if (!command) return hold(null);
      const sent = { ...done, sentOver: overlays };
      hold(sent);
      const reply = await editOverlay(projectPath, command);
      const saved = reply?.changed && !reply.queued;
      if (!saved && heldRef.current === sent) hold(null);
    },
  );

  return {
    /** The drag under way, or one just sent whose result isn't here yet. */
    held: held && (!held.sentOver || held.sentOver === overlays) ? held : null,
    onDragStart: useStableCallback((id: string, grip: ClipGrip) => {
      if (!begin(id, grip)) return false;
      selectOnTimeline({ kind: "overlay", id });
      return true;
    }),
    onDrag: useStableCallback(
      (_id: string, _grip: ClipGrip, { dx, alt }: ClipDrag) => {
        const from = heldRef.current;
        if (!from) return;
        const { snapEnabled } = useDawStore.getState();
        place(from, dx / pxPerSec, snapActive(snapEnabled, alt));
      },
    ),
    onDragEnd: finish,
    onNudge: useStableCallback((id: string, grip: ClipHandle, ms: number) => {
      const open = heldRef.current;
      const from = open && !open.sentOver ? open : begin(id, grip);
      if (!from) return;
      const { origin, span } = from;
      const sofar =
        grip === "trim-in" ? span.start - origin.start : span.end - origin.end;
      place(from, sofar + ms / 1000, false);
    }),
    onNudgeEnd: useStableCallback(
      (id: string, grip: ClipHandle) => void finish(id, grip, true),
    ),
  };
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
  const { held, ...drag } = useOverlayDrag(
    projectPath,
    program,
    pxPerSec,
    endSec,
  );
  useHoldTimelineMetrics(held !== null);
  const window = useLaneViewportWindow(true, width);
  const rows = useMemo(() => overlayRowsOf(overlays), [overlays]);
  const shown = overlays
    .map((overlay) =>
      overlay.id === held?.origin.id ? { ...overlay, ...held.span } : overlay,
    )
    .filter(
      ({ id, start, end }) =>
        id === held?.origin.id ||
        !window ||
        (end * pxPerSec >= window.leftPx && start * pxPerSec <= window.rightPx),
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
  const readout =
    held && !held.sentOver
      ? held.grip === "trim-out"
        ? held.span.end
        : held.span.start
      : null;

  return (
    <div
      className="overlay-lane"
      style={{ width }}
      data-lines={overlayLines(overlays)}
      role="group"
      aria-label="Overlays"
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
      {shown.map(({ id, kind, label, start, end, row }) => (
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
          onDoubleClick={() =>
            runPointerCommand("edit.inspect", { open: true })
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
            dragging={
              held?.origin.id === id && !held.sentOver ? held.grip : null
            }
            onSelect={onSelect}
            {...drag}
          />
        </div>
      ))}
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
