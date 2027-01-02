import type { CSSProperties } from "react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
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

function PendingEditRegion({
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
  onSelect: (id: string) => void;
  onCommitSpan: PendingEditOverlayViewProps["onCommitSpan"];
}) {
  const regionRef = useRef<HTMLDivElement>(null);
  const scheduleResizeUpdateRef = useRef<(() => void) | null>(null);
  const [portalPosition, setPortalPosition] = useState({ left: 0, top: 0 });
  const [portalReady, setPortalReady] = useState(false);
  const [overlayHeightPx, setOverlayHeightPx] = useState(0);
  const [labelActive, setLabelActive] = useState(false);
  const edgeHintId = useId();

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
  useResizeObserver(
    [regionRef, ...floatBounds],
    () => scheduleResizeUpdateRef.current?.(),
    selected || labelInPortal,
  );
  useEffect(() => {
    if ((!selected && !labelInPortal) || !regionRef.current) {
      return;
    }
    let frame = 0;
    const update = () => {
      if (regionRef.current) {
        setOverlayHeightPx(regionRef.current.getBoundingClientRect().height);
        setPortalPosition(viewportPosition(regionRef.current));
        setPortalReady(true);
      }
    };
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    scheduleResizeUpdateRef.current = schedule;
    schedule();
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    return () => {
      cancelAnimationFrame(frame);
      scheduleResizeUpdateRef.current = null;
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
    };
  }, [labelInPortal, selected, left, width]);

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
        <PendingInspectorSync
          onSync={() => scheduleResizeUpdateRef.current?.()}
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
        {...tip(pendingReasonLabel(edit.reason, edit.kind))}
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
        <span id={edgeHintId} className="sr-only">
          {PENDING_EDGE_HINT}
        </span>
        {visibleLabel}
        {buttonFor("start", canDragStart)}
        {buttonFor("end", canDragEnd)}
      </div>
      {portaledLabel}
    </>
  );
}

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
  const trackEdits = useMemo(
    () =>
      edits.filter(
        (edit) => edit.mappable && pendingEditTrackIds(edit).includes(trackId),
      ),
    [edits, trackId],
  );
  return (
    <>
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
  if (props.env) {
    return (
      <PendingEditOverlayViewContent
        {...props}
        projectEpoch={props.env.projectEpoch}
        shareCapabilities={props.env.shareCapabilities}
        shareAuthor={props.env.shareAuthor}
        frozenReview={props.env.frozenReview}
        pointerKind={props.env.pointerKind}
      />
    );
  }
  return <PendingEditOverlayViewStore {...props} />;
}
