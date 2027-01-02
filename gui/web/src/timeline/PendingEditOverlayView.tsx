import type { CSSProperties } from "react";
import { memo, useId, useMemo, useRef, useState } from "react";
import { SPACE_PLAYS } from "../keymap/typing";
import { canRetimePendingEdit } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { pickDaw, useDaw } from "../state/useDaw";
import type { PointerKind } from "../types/pointerKind";
import type { ClipRow, PendingEditView } from "../types/project";
import { describedBy } from "../ui/tipStore";
import { markerVariant, pendingKind } from "../utils/editMarkerRegistry";
import { isPendingProposalOp, pendingEditTrackIds } from "../utils/edits";
import { hitTargetProps, OWN_TAP_HIT_SURFACE_PROPS } from "./hitTargets";
import { LANE_ITEM_HINT, returnFocusOnEscape } from "./itemFocus";
import { PendingPortalLayer } from "./PendingPortalLayer";
import type { PendingDragEdge } from "./pendingEdgeDrag";
import type { PendingHitArea } from "./pendingHitAreas";
import type { PendingLaneEnv } from "./pendingLaneEnv";
import {
  PENDING_EDGE_HINT,
  pendingOverlayLabel,
  pendingOverlayName,
} from "./pendingOverlayLabel";
import { rootRem } from "./pendingOverlayViewport";
import {
  attachPendingHandleListeners,
  computePendingRegionGeometry,
  pendingReasonTip,
  usePendingOriginPlacements,
} from "./pendingRegionControls";
import {
  PendingEdgeDragActiveEffects,
  usePendingEdgeDragGesture,
} from "./usePendingEdgeDragGesture";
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

function renderPendingHandleButton(opts: {
  edge: PendingDragEdge;
  available: boolean;
  edit: PendingEditView;
  start: number;
  end: number;
  selected: boolean;
  edgeHintId: string;
  stopMap: Map<number, () => void>;
  currentGesture: ReturnType<
    typeof usePendingEdgeDragGesture
  >["currentGesture"];
  onSelect: (id: string) => void;
  beginDrag: ReturnType<typeof usePendingEdgeDragGesture>["beginDrag"];
  moveDrag: ReturnType<typeof usePendingEdgeDragGesture>["moveDrag"];
  finishDrag: ReturnType<typeof usePendingEdgeDragGesture>["finishDrag"];
  cancelGesture: () => void;
}) {
  const {
    edge,
    available,
    edit,
    start,
    end,
    selected,
    edgeHintId,
    stopMap,
    currentGesture,
    onSelect,
    beginDrag,
    moveDrag,
    finishDrag,
    cancelGesture,
  } = opts;
  if (!available) return null;
  return (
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
        const target = event.currentTarget;
        try {
          target.setPointerCapture(event.pointerId);
        } catch {
          return;
        }
        if (!beginDrag(edge, event.pointerId, event.clientX, event.altKey)) {
          try {
            target.releasePointerCapture?.(event.pointerId);
          } catch {}
          return;
        }
        attachPendingHandleListeners({
          target,
          pid: event.pointerId,
          stopMap,
          currentGesture,
          moveDrag,
          finishDrag,
          cancelGesture,
        });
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
  );
}

function renderPendingRegionOverlay(opts: {
  regionRef: React.RefObject<HTMLDivElement | null>;
  edit: PendingEditView;
  span: PendingEditView["timeline_spans"][number];
  start: number;
  selected: boolean;
  isSplit: boolean;
  tabStop: boolean;
  coarseHandles: boolean;
  coarsePointer: boolean;
  regionStyle: CSSProperties;
  inlineLabel: boolean;
  regionLabel: string;
  canDragStart: boolean;
  canDragEnd: boolean;
  setLabelActive: (next: boolean) => void;
  onSelect: (id: string) => void;
  handleBtnOpts: Omit<
    Parameters<typeof renderPendingHandleButton>[0],
    "edge" | "available"
  >;
}) {
  const {
    regionRef,
    edit,
    span,
    start,
    selected,
    isSplit,
    tabStop,
    coarseHandles,
    coarsePointer,
    regionStyle,
    inlineLabel,
    regionLabel,
    canDragStart,
    canDragEnd,
    setLabelActive,
    onSelect,
    handleBtnOpts,
  } = opts;
  return (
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
        const next = event.relatedTarget;
        if (!(next instanceof Node && regionRef.current?.contains(next))) {
          setLabelActive(false);
        }
      }}
      {...pendingReasonTip(edit.reason, edit.kind)}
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
      {inlineLabel ? (
        <span className="pending-label" aria-hidden="true">
          {regionLabel}
        </span>
      ) : null}
      {renderPendingHandleButton({
        ...handleBtnOpts,
        edge: "start",
        available: canDragStart,
      })}
      {renderPendingHandleButton({
        ...handleBtnOpts,
        edge: "end",
        available: canDragEnd,
      })}
    </div>
  );
}

type PendingRegionProps = {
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
  rootRemPx: number;
  onSelect: (id: string) => void;
  onCommitSpan: PendingEditOverlayViewProps["onCommitSpan"];
};

const PendingEditRegion = memo(function PendingEditRegion(
  props: PendingRegionProps,
) {
  const {
    edit,
    span,
    hitArea,
    zoomPxPerSec,
    selected,
    pointerKind,
    timelineWidthPx,
    tabStop,
    edgeHintId,
    rootRemPx,
    onSelect,
  } = props;
  const regionRef = useRef<HTMLDivElement>(null);
  const [overlayHeightPx, setOverlayHeightPx] = useState(0);
  const [labelActive, setLabelActive] = useState(false);

  const { isSplit, startPlacement, endPlacement, canDragStart, canDragEnd } =
    usePendingOriginPlacements(props);
  const drag = usePendingEdgeDragGesture({
    ...props,
    startPlacement,
    endPlacement,
  });
  const { start, end, left, width, coarsePointer, coarseHandles, regionStyle } =
    computePendingRegionGeometry({
      edit,
      span,
      hitArea,
      zoomPxPerSec,
      dragging: drag.dragging,
      gesture: drag.gesture,
      livePreview: drag.livePreview,
      pointerKind,
      selected,
      overlayHeightPx,
      timelineWidthPx,
      rootRemPx,
    });
  const inlineLabel = width >= LABEL_INLINE_WIDTH_REM * rootRemPx;
  const labelInPortal = !inlineLabel && (labelActive || selected);
  const regionLabel = pendingOverlayLabel(edit);
  const handleDragStopRef = useRef(new Map<number, () => void>());
  return (
    <>
      {drag.activeEffectsProps ? (
        <PendingEdgeDragActiveEffects {...drag.activeEffectsProps} />
      ) : null}
      {selected || labelInPortal ? (
        <PendingPortalLayer
          regionRef={regionRef}
          left={left}
          width={width}
          labelInPortal={labelInPortal}
          selected={selected}
          regionLabel={regionLabel}
          onCoarseHeight={
            coarsePointer && selected ? setOverlayHeightPx : undefined
          }
        />
      ) : null}
      {renderPendingRegionOverlay({
        regionRef,
        edit,
        span,
        start,
        selected,
        isSplit,
        tabStop,
        coarseHandles,
        coarsePointer,
        regionStyle,
        inlineLabel,
        regionLabel,
        canDragStart,
        canDragEnd,
        setLabelActive,
        onSelect,
        handleBtnOpts: {
          edit,
          start,
          end,
          selected,
          edgeHintId,
          stopMap: handleDragStopRef.current,
          currentGesture: drag.currentGesture,
          onSelect,
          beginDrag: drag.beginDrag,
          moveDrag: drag.moveDrag,
          finishDrag: drag.finishDrag,
          cancelGesture: drag.cancelGesture,
        },
      })}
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
  rootRemPx: rootRemPxProp,
}: PendingEditOverlayViewProps & {
  projectEpoch: number;
  shareCapabilities: string[] | null;
  shareAuthor: string | null;
  frozenReview: boolean;
  pointerKind: PointerKind;
  rootRemPx?: number;
}) {
  const edgeHintId = useId();
  const rootRemPx = rootRemPxProp ?? rootRem();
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
              rootRemPx={rootRemPx}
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
          rootRemPx={env.rootRemPx}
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
        rootRemPx={env.rootRemPx}
      />
    );
  }
  return <PendingEditOverlayViewStore {...props} />;
}
