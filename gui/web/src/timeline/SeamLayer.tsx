import {
  memo,
  type RefObject,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { commitSeamRoll, seamRollLimits } from "../commands/seamRoll";
import { clipsTouch } from "../edit/joinRender";
import { type Seam, seamsForLane, seamTitle } from "../edit/seam";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { SeamDiamondView, type SeamRoll } from "../system/Seam";
import type { RollPreview } from "../utils/clipEdgePreview";
import { clipTimeScale } from "../utils/clipTiming";
import { joinKind, markerLabel } from "../utils/editMarkerRegistry";
import { formatRulerTime } from "../utils/time";
import { dragMayStart } from "./hitReplay";
import { hitTargetProps } from "./hitTargets";
import type { LaneViewportWindow } from "./useLaneViewportWindow";
import { visibleSeamIndices } from "./visibleLaneItems";

interface SeamLayerProps {
  trackId: string;
  zoomPxPerSec: number;
  rollPreview: RollPreview | null;
  onRollPreview: (preview: RollPreview | null) => void;
  isMoving: (clipId: string) => boolean;
  onSelectSeam: (seamId: string) => void;
  viewWindow?: LaneViewportWindow | null;
  retainClipIds?: ReadonlySet<string>;
}

function drawn(seam: Seam): boolean {
  return seam.abuts || seam.kind === "cut";
}

function seamLabel(seam: Seam): string {
  const at = formatRulerTime(seam.joinSec, 0.1);
  return seam.kind === "cut" ? `Cut at ${at}` : `Split at ${at}`;
}

function seamDetail(seam: Seam): string {
  const join = `${markerLabel(joinKind(seam.right))} join`;
  return seam.kind === "cut" ? `${seamTitle(seam)} · ${join}` : join;
}

function announceSeamError(message: string): void {
  useDawStore.getState().announceStatus(message, { tone: "error" });
}

const seamTextCache = new WeakMap<Seam, { label: string; detail: string }>();

function seamTexts(seam: Seam): { label: string; detail: string } {
  let cached = seamTextCache.get(seam);
  if (!cached) {
    cached = { label: seamLabel(seam), detail: seamDetail(seam) };
    seamTextCache.set(seam, cached);
  }
  return cached;
}

const SeamDiamond = memo(function SeamDiamond({
  seam,
  zoomPxPerSec,
  zoomRef,
  rolledSec,
  selected,
  rollable,
  onSelect,
  onRollPreview,
}: {
  seam: Seam;
  zoomPxPerSec: number;
  zoomRef: RefObject<number>;
  rolledSec: number;
  selected: boolean;
  rollable: boolean;
  onSelect: (seamId: string) => void;
  onRollPreview: (preview: RollPreview | null) => void;
}) {
  // A roll moves source time; the left clip's rate turns it into timeline time.
  const leftScale = clipTimeScale(seam.left);
  const { label, detail } = seamTexts(seam);
  const latestRef = useRef({
    seam,
    zoomRef,
    leftScale,
    onSelect,
    onRollPreview,
  });
  latestRef.current = { seam, zoomRef, leftScale, onSelect, onRollPreview };
  const [{ handleSelect, roll }] = useState(() => ({
    handleSelect: () => {
      const { seam: s, onSelect: select } = latestRef.current;
      select(s.id);
    },
    roll: {
      getPxPerSec: () =>
        latestRef.current.zoomRef.current * latestRef.current.leftScale,
      acceptsPointer: dragMayStart,
      limits: () => seamRollLimits(latestRef.current.seam.id),
      onCommit: (deltaMs: number) =>
        commitSeamRoll(latestRef.current.seam.id, deltaMs, announceSeamError),
      onPreview: (deltaMs: number | null) => {
        const {
          seam: s,
          leftScale: sc,
          onRollPreview: preview,
        } = latestRef.current;
        preview(
          deltaMs === null
            ? null
            : {
                leftClipId: s.left.id,
                rightClipId: s.right.id,
                deltaSec: deltaMs / 1000,
                ...(sc !== 1 && { leftScale: sc }),
              },
        );
      },
    } satisfies SeamRoll,
  }));
  const hit = hitTargetProps("roll", seam.right.id, seam.joinSec, {
    selected,
    fixed: !rollable,
  });
  return (
    <span
      className="seam-mark"
      data-lane-seam-id={seam.id}
      style={{ left: (seam.joinSec + rolledSec * leftScale) * zoomPxPerSec }}
    >
      <SeamDiamondView
        form="diamond"
        kind={seam.kind}
        label={label}
        detail={detail}
        selected={selected}
        roll={roll}
        hit={hit}
        onSelect={handleSelect}
      />
    </span>
  );
});

export const SeamLayer = memo(function SeamLayer({
  trackId,
  zoomPxPerSec,
  rollPreview,
  onRollPreview,
  isMoving,
  onSelectSeam,
  viewWindow = null,
  retainClipIds,
}: SeamLayerProps) {
  const zoomRef = useRef(zoomPxPerSec);
  useInsertionEffect(() => {
    zoomRef.current = zoomPxPerSec;
  }, [zoomPxPerSec]);
  const { lane, boundaries, records, selectedId, canEdit } = useDaw((s) => ({
    lane: s.project?.clips.tracks[trackId],
    boundaries: s.project?.edit_boundaries,
    records: s.project?.applied_edits.records,
    selectedId:
      s.selection?.kind === "seam" &&
      (!s.selection.trackId || s.selection.trackId === trackId)
        ? s.selection.id
        : null,
    canEdit: canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities),
  }));
  const seams = useMemo(
    () => seamsForLane(lane, boundaries, records, trackId),
    [lane, boundaries, records, trackId],
  );
  const drawnSeams = useMemo(
    () =>
      seams.filter(
        (seam) =>
          drawn(seam) && !isMoving(seam.left.id) && !isMoving(seam.right.id),
      ),
    [seams, isMoving],
  );
  const visibleSeams = useMemo(() => {
    const indices = visibleSeamIndices({
      seams: drawnSeams,
      zoomPxPerSec,
      window: viewWindow,
      selectedSeamId: selectedId,
      rollPreview,
      retainClipIds,
    });
    return indices.map((i) => drawnSeams[i]!);
  }, [
    drawnSeams,
    viewWindow,
    zoomPxPerSec,
    selectedId,
    rollPreview,
    retainClipIds,
  ]);
  return (
    <>
      {visibleSeams.map((seam) => (
        <SeamDiamond
          key={seam.id}
          seam={seam}
          zoomPxPerSec={zoomPxPerSec}
          zoomRef={zoomRef}
          rolledSec={
            rollPreview?.leftClipId === seam.left.id &&
            rollPreview.rightClipId === seam.right.id
              ? rollPreview.deltaSec
              : 0
          }
          selected={selectedId === seam.id}
          rollable={canEdit && clipsTouch(seam.left, seam.right)}
          onSelect={onSelectSeam}
          onRollPreview={onRollPreview}
        />
      ))}
    </>
  );
});
