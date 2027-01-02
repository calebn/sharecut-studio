import type { CSSProperties, RefObject } from "react";
import { memo, useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTriggerEffect } from "../hooks/useTriggerEffect";
import { SPACE_PLAYS } from "../keymap/typing";
import { canRetimePendingEdit } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import type { PointerKind } from "../types/pointerKind";
import type { ClipRow, PendingEditView } from "../types/project";
import { tip } from "../ui/tip";
import { describedBy } from "../ui/tipStore";
import { useResizeObserver } from "../ui/useResizeObserver";
import { markerVariant, pendingKind } from "../utils/editMarkerRegistry";
import { isPendingProposalOp, pendingEditTrackIds } from "../utils/edits";
import { pendingReasonLabel } from "../utils/pendingEditLabels";
import { clipsForOriginTrack } from "../utils/timebase";
import { hitTargetProps, OWN_TAP_HIT_SURFACE_PROPS } from "./hitTargets";
import { LANE_ITEM_HINT, returnFocusOnEscape } from "./itemFocus";
import {
  canShowPendingCoarseHandles,
  pendingCoarseHandleCenters,
} from "./pendingCoarseControls";
import {
  type PendingDragEdge,
  pendingEdgePlacement,
  pendingOuterEndpoint,
  previewedSpan,
} from "./pendingEdgeDrag";
import { pendingHandleGeometry } from "./pendingHandleGeometry";
import { type PendingHitArea, pendingHitBox } from "./pendingHitAreas";
import type { PendingLaneEnv } from "./pendingLaneEnv";
import {
  PENDING_EDGE_HINT,
  pendingOverlayLabel,
  pendingOverlayName,
} from "./pendingOverlayLabel";
import {
  floatBounds,
  rootRem,
  touchTargetPx,
  viewportPosition,
} from "./pendingOverlayViewport";
import { pendingOverlayWidthPx } from "./pendingOverlayWidth";
import { usePendingEdgeDragGesture } from "./usePendingEdgeDragGesture";
import "./PendingEditOverlay.css";

export interface PendingEditOverlayViewProps {
  edits: readonly PendingEditView[];
  trackId: string;
  zoomPxPerSec: number;
  selectedId?: string | null;
  selected?: boolean;
  projectPath: string;
  timelineWidthPx: number;
  clipsByTrack: Record<string, ClipRow[]>;
  canAdjust: boolean;
  tabStop?: boolean;
  hitAreas?: ReadonlyMap<string, PendingHitArea>;
  hitArea?: PendingHitArea;
  onlySpan?: number;
  env?: PendingLaneEnv;
  onSelect: (id: string) => void;
  onCommitSpan: (
    projectPath: string,
    projectEpoch: number,
    editId: string,
    expectedSourceStart: number,
    expectedSourceEnd: number,
    sourceStart: number,
    sourceEnd: number,
  ) => Promise<void> | void;
}

const LABEL_INLINE_WIDTH_REM = 9;

function PendingInspectorSync({ onSync }: { onSync: () => void }) {
  const inspectorKey = useDawStore((s) => s.inspectorKey);
  useTriggerEffect(() => {
    onSync();
  }, [inspectorKey]);
  return null;
}

function PendingLabelPortalEffects({
  regionRef,
  left,
  width,
  labelInPortal,
  selected,
  onMeasure,
}: {
  regionRef: RefObject<HTMLDivElement | null>;
  left: number;
  width: number;
  labelInPortal: boolean;
  selected: boolean;
  onMeasure: (heightPx: number, pos: { left: number; top: number }) => void;
}) {
  const scheduleRef = useRef<(() => void) | null>(null);
  useResizeObserver(
    [regionRef, ...floatBounds],
    () => scheduleRef.current?.(),
    true,
  );
  useEffect(() => {
    const el = regionRef.current;
    if (!el) {
      return;
    }
    let frame = 0;
    const update = () => {
      if (regionRef.current) {
        onMeasure(
          regionRef.current.getBoundingClientRect().height,
          viewportPosition(regionRef.current),
        );
      }
    };
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    scheduleRef.current = schedule;
    schedule();
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    return () => {
      cancelAnimationFrame(frame);
      scheduleRef.current = null;
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
    };
  }, [regionRef, labelInPortal, selected, left, width, onMeasure]);
  return <PendingInspectorSync onSync={() => scheduleRef.current?.()} />;
}

const PendingEditRegion = memo(function PendingEditRegion({
  edit,
  span,
  spanIndex,
  hitArea,
  trackId,
  zoomPxPerSec,
  selected,
  projectPath,
  projectEpoch,
  pointerKind,
  timelineWidthPx,
  clipsByTrack,
  canAdjust,
  tabStop,
  edgeHintId,
  onSelect,
  onCommitSpan,
}: {
  edit: PendingEditView;
  span: PendingEditView["timeline_spans"][number];
  spanIndex: number;
  hitArea: PendingHitArea | undefined;
  trackId: string;
  zoomPxPerSec: number;
  selected: boolean;
  projectPath: string;
  projectEpoch: number;
  pointerKind: PointerKind;
  timelineWidthPx: number;
  clipsByTrack: Record<string, ClipRow[]>;
  canAdjust: boolean;
  tabStop: boolean;
  edgeHintId: string;
  onSelect: (id: string) => void;
  onCommitSpan: PendingEditOverlayViewProps["onCommitSpan"];
}) {
  const regionRef = useRef<HTMLDivElement>(null);
  const [portalPosition, setPortalPosition] = useState({ left: 0, top: 0 });
  const [portalReady, setPortalReady] = useState(false);
  const [overlayHeightPx, setOverlayHeightPx] = useState(0);
  const [labelActive, setLabelActive] = useState(false);

  const isSplit = edit.type === "split";
  const isTimelineProposal =
    edit.timebase === "timeline" || isPendingProposalOp(edit.type);
  const originClips = useMemo(
    () => clipsForOriginTrack(clipsByTrack, edit.track_id),
    [clipsByTrack, edit.track_id],
  );
  const isOriginLane = trackId === edit.track_id;
  const startPlacement =
    isOriginLane &&
    !isTimelineProposal &&
    edit.source_start != null &&
    !edit.exact_range
      ? pendingEdgePlacement(
          originClips,
          edit.source_start,
          edit.source_start_timeline ?? Number.NaN,
        )
      : null;
  const endPlacement =
    isOriginLane &&
    !isTimelineProposal &&
    edit.source_end != null &&
    !edit.exact_range
      ? pendingEdgePlacement(
          originClips,
          edit.source_end,
          edit.source_end_timeline ?? Number.NaN,
        )
      : null;
  const canDragStart =
    !isSplit &&
    !isTimelineProposal &&
    canAdjust &&
    pendingOuterEndpoint(
      "start",
      edit.source_start_timeline,
      edit.timeline_spans[0]?.start ?? span.start,
      edit.timeline_spans.at(-1)?.end ?? span.end,
    ) &&
    edit.source_start_timeline != null &&
    startPlacement != null &&
    spanIndex === 0;
  const canDragEnd =
    !isSplit &&
    !isTimelineProposal &&
    canAdjust &&
    pendingOuterEndpoint(
      "end",
      edit.source_end_timeline,
      edit.timeline_spans[0]?.start ?? span.start,
      edit.timeline_spans.at(-1)?.end ?? span.end,
    ) &&
    edit.source_end_timeline != null &&
    endPlacement != null &&
    spanIndex === edit.timeline_spans.length - 1;
  const {
    currentGesture,
    gesture,
    dragging,
    livePreview,
    cancelGesture,
    beginDrag,
    moveDrag,
    finishDrag,
  } = usePendingEdgeDragGesture({
    edit,
    projectPath,
    projectEpoch,
    zoomPxPerSec,
    selected,
    canAdjust,
    startPlacement,
    endPlacement,
    onSelect,
    onCommitSpan,
  });
  const { start, end } = previewedSpan(
    span,
    livePreview && gesture.kind !== "idle" ? gesture.edge : null,
    livePreview?.timelinePoint,
  );
  const visibleWidth = pendingOverlayWidthPx(
    edit.type,
    (end - start) * zoomPxPerSec,
  );
  const regionCenter = ((start + end) / 2) * zoomPxPerSec;
  const box = pendingHitBox(hitArea, dragging, regionCenter, visibleWidth);
  const coarsePointer = pointerKind === "coarse";
  // Read only where it is used: it asks the browser for a style.
  const coarseTargetPx = coarsePointer && selected ? touchTargetPx() : 0;
  const coarseHandleGeometryReady =
    coarsePointer &&
    selected &&
    canShowPendingCoarseHandles(visibleWidth, overlayHeightPx, coarseTargetPx);
  const coarseCenters = coarseHandleGeometryReady
    ? pendingCoarseHandleCenters(
        start * zoomPxPerSec,
        end * zoomPxPerSec,
        timelineWidthPx,
        coarseTargetPx,
      )
    : null;
  const coarseHandles = coarseCenters !== null;
  const { handleHalfWidth, startHandleOffset, endHandleOffset } =
    pendingHandleGeometry({
      coarseHandles,
      coarseTargetPx,
      coarseCenters,
      timelineWidthPx,
      zoomPxPerSec,
      start,
      end,
    });
  const regionOffset = regionCenter - box.left;
  const { left, width } = box;
  const regionStyle: CSSProperties & {
    "--pending-region-width": string;
    "--pending-region-offset": string;
    "--pending-handle-start-offset": string;
    "--pending-handle-end-offset": string;
    "--pending-handle-half-width": string;
  } = {
    left,
    width,
    "--pending-region-width": `${visibleWidth}px`,
    "--pending-region-offset": `${regionOffset}px`,
    "--pending-handle-start-offset": `${startHandleOffset}px`,
    "--pending-handle-end-offset": `${endHandleOffset}px`,
    "--pending-handle-half-width": `${handleHalfWidth}px`,
  };
  const regionLabel = pendingOverlayLabel(edit);

  const focusRemainsInRegion = (relatedTarget: EventTarget | null) =>
    relatedTarget instanceof Node && regionRef.current?.contains(relatedTarget);

  const labelInPortal =
    width < LABEL_INLINE_WIDTH_REM * rootRem() && (labelActive || selected);
  const handleMeasurePortal = useMemo(
    () => (heightPx: number, pos: { left: number; top: number }) => {
      setOverlayHeightPx(heightPx);
      setPortalPosition(pos);
      setPortalReady(true);
    },
    [],
  );
  const reasonTip = useMemo(
    () => tip(pendingReasonLabel(edit.reason, edit.kind)),
    [edit.reason, edit.kind],
  );

  const buttonFor = (edge: PendingDragEdge, available: boolean) =>
    available ? (
      <button
        type="button"
        className={`pending-handle ${edge}`}
        {...hitTargetProps(
          edge === "start" ? "pending-start" : "pending-end",
          edit.id,
          edge === "start" ? start : end,
          { selected, detail: edit.type },
        )}
        tabIndex={-1}
        aria-label={edge === "start" ? "Start edge" : "End edge"}
        aria-describedby={edgeHintId}
        onClick={(event) => {
          event.stopPropagation();
          onSelect(edit.id);
        }}
        onPointerDown={(event) => {
          event.stopPropagation();
          try {
            event.currentTarget.setPointerCapture(event.pointerId);
          } catch {
            return;
          }
          beginDrag(edge, event.pointerId, event.clientX, event.altKey);
        }}
        onPointerMove={(event) =>
          moveDrag(event.pointerId, event.clientX, event.altKey)
        }
        onPointerUp={(event) =>
          void finishDrag(event.pointerId, event.clientX, event.altKey)
        }
        onPointerCancel={(event) => {
          if (
            currentGesture.current.kind === "dragging" &&
            currentGesture.current.pointerId === event.pointerId
          ) {
            cancelGesture();
          }
        }}
        onLostPointerCapture={(event) => {
          if (
            currentGesture.current.kind === "dragging" &&
            currentGesture.current.pointerId === event.pointerId
          ) {
            cancelGesture();
          }
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation();
            const dragging = currentGesture.current.kind !== "idle";
            cancelGesture();
            if (!dragging) returnFocusOnEscape(event);
          }
        }}
      />
    ) : null;

  const visibleLabel =
    width >= LABEL_INLINE_WIDTH_REM * rootRem() ? (
      <span className="pending-label" aria-hidden="true">
        {regionLabel}
      </span>
    ) : null;
  const portaledLabel =
    labelInPortal && portalReady && typeof document !== "undefined"
      ? createPortal(
          <span
            className="pending-label pending-label--floating"
            style={{ left: portalPosition.left, top: portalPosition.top }}
            aria-hidden="true"
          >
            {regionLabel}
          </span>,
          document.body,
        )
      : null;
  return (
    <>
      {selected || labelInPortal ? (
        <PendingLabelPortalEffects
          regionRef={regionRef}
          left={left}
          width={width}
          labelInPortal={labelInPortal}
          selected={selected}
          onMeasure={handleMeasurePortal}
        />
      ) : null}
      <div
        ref={regionRef}
        className={`pending-overlay ${markerVariant(pendingKind(edit.type))}${selected ? " selected" : ""}`}
        data-pending-id={edit.id}
        style={regionStyle}
        data-coarse-handles={coarseHandles ? "ready" : undefined}
        data-coarse-pointer={coarsePointer ? "true" : undefined}
        onPointerEnter={() => setLabelActive(true)}
        onPointerLeave={() =>
          setLabelActive(
            Boolean(regionRef.current?.contains(document.activeElement)),
          )
        }
        onFocusCapture={() => setLabelActive(true)}
        onBlurCapture={(event) => {
          if (!focusRemainsInRegion(event.relatedTarget)) {
            setLabelActive(false);
          }
        }}
        {...reasonTip}
      >
        <button
          type="button"
          className="pending-hit"
          {...SPACE_PLAYS}
          {...(isSplit
            ? hitTargetProps("pending-flag", edit.id, start, {
                selected,
                detail: edit.type,
              })
            : OWN_TAP_HIT_SURFACE_PROPS)}
          aria-label={pendingOverlayName(edit)}
          aria-pressed={selected}
          tabIndex={tabStop ? 0 : -1}
          data-lane-start={span.start}
          data-lane-end={span.end}
          {...describedBy(LANE_ITEM_HINT)}
          onClick={(event) => {
            event.stopPropagation();
            event.currentTarget.focus({ preventScroll: true });
            onSelect(edit.id);
          }}
        />
        {visibleLabel}
        {buttonFor("start", canDragStart)}
        {buttonFor("end", canDragEnd)}
      </div>
      {portaledLabel}
    </>
  );
});

function PendingEditOverlayViewContent({
  edits,
  trackId,
  zoomPxPerSec,
  selectedId,
  selected: selectedOverride,
  projectPath,
  projectEpoch,
  shareCapabilities,
  shareAuthor,
  frozenReview,
  pointerKind,
  timelineWidthPx,
  clipsByTrack,
  canAdjust,
  tabStop = true,
  hitAreas,
  hitArea,
  onlySpan,
  onSelect,
  onCommitSpan,
}: PendingEditOverlayViewProps & {
  projectEpoch: number;
  shareCapabilities: string[] | null;
  shareAuthor: string | null;
  frozenReview: boolean;
  pointerKind: PointerKind;
}) {
  const edgeHintId = useId();
  const trackEdits = useMemo(
    () =>
      edits.filter(
        (edit) => edit.mappable && pendingEditTrackIds(edit).includes(trackId),
      ),
    [edits, trackId],
  );
  return (
    <>
      {trackEdits.length > 0 ? (
        <span id={edgeHintId} className="sr-only">
          {PENDING_EDGE_HINT}
        </span>
      ) : null}
      {trackEdits.flatMap((edit) =>
        edit.timeline_spans.map((span, spanIndex) =>
          onlySpan !== undefined && onlySpan !== spanIndex ? null : (
            <PendingEditRegion
              key={`${projectPath}:${projectEpoch}:${edit.id}-${spanIndex}`}
              edit={edit}
              span={span}
              spanIndex={spanIndex}
              hitArea={hitArea ?? hitAreas?.get(`${edit.id}-${spanIndex}`)}
              trackId={trackId}
              zoomPxPerSec={zoomPxPerSec}
              selected={selectedOverride ?? selectedId === edit.id}
              projectPath={projectPath}
              projectEpoch={projectEpoch}
              pointerKind={pointerKind}
              timelineWidthPx={timelineWidthPx}
              clipsByTrack={clipsByTrack}
              canAdjust={
                canAdjust &&
                canRetimePendingEdit(
                  projectPath,
                  shareCapabilities,
                  shareAuthor,
                  edit.author,
                  frozenReview,
                ) &&
                !edit.exact_range &&
                edit.timebase !== "timeline" &&
                !isPendingProposalOp(edit.type) &&
                edit.source_start != null &&
                edit.source_end != null
              }
              tabStop={tabStop}
              edgeHintId={edgeHintId}
              onSelect={onSelect}
              onCommitSpan={onCommitSpan}
            />
          ),
        ),
      )}
    </>
  );
}

function PendingEditOverlayViewStore(props: PendingEditOverlayViewProps) {
  const { projectEpoch, shareCapabilities, shareAuthor, frozenReview } = useDaw(
    pickDaw("projectEpoch", "shareCapabilities", "shareAuthor", "frozenReview"),
  );
  const pointerKind = useDawStore((state) => state.pointerKind);
  return (
    <PendingEditOverlayViewContent
      {...props}
      projectEpoch={projectEpoch}
      shareCapabilities={shareCapabilities}
      shareAuthor={shareAuthor}
      frozenReview={frozenReview}
      pointerKind={pointerKind}
    />
  );
}

export function PendingEditOverlayView(props: PendingEditOverlayViewProps) {
  const { env } = props;
  if (env) {
    if (props.onlySpan !== undefined && props.edits.length === 1) {
      const edit = props.edits[0]!;
      const span = edit.timeline_spans[props.onlySpan];
      if (
        !edit.mappable ||
        !span ||
        !pendingEditTrackIds(edit).includes(props.trackId)
      ) {
        return null;
      }
      return (
        <PendingEditRegion
          key={`${props.projectPath}:${env.projectEpoch}:${edit.id}-${props.onlySpan}`}
          edit={edit}
          span={span}
          spanIndex={props.onlySpan}
          hitArea={
            props.hitArea ?? props.hitAreas?.get(`${edit.id}-${props.onlySpan}`)
          }
          trackId={props.trackId}
          zoomPxPerSec={props.zoomPxPerSec}
          selected={props.selected ?? props.selectedId === edit.id}
          projectPath={props.projectPath}
          projectEpoch={env.projectEpoch}
          pointerKind={env.pointerKind}
          timelineWidthPx={props.timelineWidthPx}
          clipsByTrack={props.clipsByTrack}
          canAdjust={
            props.canAdjust &&
            canRetimePendingEdit(
              props.projectPath,
              env.shareCapabilities,
              env.shareAuthor,
              edit.author,
              env.frozenReview,
            ) &&
            !edit.exact_range &&
            edit.timebase !== "timeline" &&
            !isPendingProposalOp(edit.type) &&
            edit.source_start != null &&
            edit.source_end != null
          }
          tabStop={props.tabStop ?? true}
          edgeHintId={env.edgeHintId}
          onSelect={props.onSelect}
          onCommitSpan={props.onCommitSpan}
        />
      );
    }
    return (
      <PendingEditOverlayViewContent
        {...props}
        projectEpoch={env.projectEpoch}
        shareCapabilities={env.shareCapabilities}
        shareAuthor={env.shareAuthor}
        frozenReview={env.frozenReview}
        pointerKind={env.pointerKind}
      />
    );
  }
  return <PendingEditOverlayViewStore {...props} />;
}
