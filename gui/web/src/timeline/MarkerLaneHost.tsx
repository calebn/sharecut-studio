import { useCallback, useMemo, useRef, useState } from "react";
import { updateChapter, updateSocialClip } from "../api";
import { chapterListSettled } from "../commands/chapters";
import { executePointerCommand } from "../commands/pointer";
import { announceFailure, runAndAnnounceRefusal } from "../commands/refusal";
import { SPACE_PLAYS } from "../keymap/typing";
import { presenceAnchor, presenceAnchorProps } from "../presence/anchors";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { type MarkerGrip, MarkerLane } from "../system/MarkerLane";
import { type LaneMarker, markerEnd } from "../system/markerLayout";
import type {
  ChapterMarker,
  SocialClipView,
  TimelineComment,
} from "../types/project";
import { tip } from "../ui/tip";
import { isChapterRefusal } from "../utils/apiError";
import {
  chapterEditRefusal,
  snapChapterTime,
  timedChapters,
} from "../utils/chapterRules";
import { formatTimeShort } from "../utils/time";
import { toastCopy } from "../utils/toastCatalog";
import { useStableCallback } from "../utils/useStableCallback";
import type { ClippingFlag } from "./clippingFlags";
import { hitTargetProps } from "./hitTargets";
import { windowedIntervals } from "./intervalWindow";
import { chapterMarkerId, laneMarkers, movedMarker } from "./laneMarkers";
import { useLaneViewportWindow } from "./useLaneViewportWindow";

const flagStartOf = (flag: ClippingFlag): number => flag.start;
const flagEndOf = (flag: ClippingFlag): number => flag.end;

type HeldMove = {
  origin: Extract<LaneMarker, { kind: "chapter" | "clip" }>;
  grip: MarkerGrip;
  delta: number;
};

function sameSource(
  marker: LaneMarker | undefined,
  origin: HeldMove["origin"],
): boolean {
  return (
    marker?.kind === origin.kind &&
    marker.start === origin.start &&
    markerEnd(marker) === markerEnd(origin)
  );
}

const NO_FLAGS: readonly ClippingFlag[] = [];
const LANE_ANCHOR = presenceAnchorProps(presenceAnchor("markers"));
const CLIPPING_ANCHOR = presenceAnchorProps(
  presenceAnchor("markers", "clipping"),
);

const HIT_KIND = {
  chapter: "chapter",
  clip: "social-clip",
  comment: "comment",
} as const;

export interface MarkerLaneHostProps {
  chapters: readonly ChapterMarker[];
  socialClips: readonly SocialClipView[];
  comments: readonly TimelineComment[];
  selected: readonly string[];
  zoomPxPerSec: number;
  width: number;
  duration: number;
  readOnly: boolean;
  onMoveChapter?: (
    chapter: ChapterMarker,
    nextTime: number,
  ) => void | Promise<void>;
  onMoveSocial?: (
    id: string,
    start: number,
    end: number,
  ) => void | Promise<void>;
  onAddChapter?: (seconds: number, title: string) => void | Promise<void>;
  clippingFlags?: readonly ClippingFlag[];
  onSelectChapter: (chapter: ChapterMarker) => void;
  onSelectSocial: (clip: SocialClipView) => void;
  onSelectComment: (comment: TimelineComment) => void;
  onSelectClipping?: (flag: ClippingFlag) => void;
  /** Optional horizontal window in lane px for virtualizing mounted markers and clipping flags. */
  visibleRangePx?: { startPx: number; endPx: number } | null;
}

export function MarkerLaneHost({
  chapters,
  socialClips,
  comments,
  selected,
  zoomPxPerSec,
  width,
  duration,
  readOnly,
  onMoveChapter,
  onMoveSocial,
  onAddChapter,
  clippingFlags = NO_FLAGS,
  onSelectChapter,
  onSelectSocial,
  onSelectComment,
  onSelectClipping,
  visibleRangePx = null,
}: MarkerLaneHostProps) {
  const [preview, setPreview] = useState<HeldMove | null>(null);
  const held = useRef<HeldMove | null>(null);
  /** A chapter's id is its time, so a re-grab before its save settles would start from a stale origin. */
  const saving = useRef(new Set<string>());
  const [adding, setAdding] = useState<{ at: number } | null>(null);
  const addable = onAddChapter != null && !readOnly;
  const onAdd = useCallback(
    (seconds: number) => setAdding({ at: seconds }),
    [],
  );
  const onAddCancel = useCallback(() => setAdding(null), []);
  const onAddCommit = useCallback(
    (seconds: number, title: string) => {
      setAdding(null);
      void onAddChapter?.(seconds, title);
    },
    [onAddChapter],
  );
  const timed = useMemo(() => timedChapters(chapters), [chapters]);
  const authoritativeMarkers = useMemo(
    () =>
      laneMarkers({
        chapters,
        socialClips,
        comments,
      }),
    [chapters, socialClips, comments],
  );
  const markers = useMemo(
    () =>
      authoritativeMarkers.map((marker) =>
        preview &&
        marker.id === preview.origin.id &&
        sameSource(marker, preview.origin)
          ? movedMarker(preview.origin, preview.grip, preview.delta, duration)
          : marker,
      ),
    [authoritativeMarkers, preview, duration],
  );
  const markersById = useMemo(
    () => new Map(markers.map((marker) => [marker.id, marker])),
    [markers],
  );
  const authoritativeMarkersById = useMemo(
    () => new Map(authoritativeMarkers.map((marker) => [marker.id, marker])),
    [authoritativeMarkers],
  );
  const selectedIdSet = useMemo(() => new Set(selected), [selected]);
  const [focusedClippingId, setFocusedClippingId] = useState<string | null>(
    null,
  );
  const clippingIndexById = useMemo(
    () => new Map(clippingFlags.map((flag, idx) => [flag.id, idx])),
    [clippingFlags],
  );
  const visibleClippingFlags = useMemo(() => {
    if (!visibleRangePx) return clippingFlags;
    const { startPx, endPx } = visibleRangePx;
    if (zoomPxPerSec <= 0) {
      return clippingFlags.filter((flag) => {
        if (flag.id === focusedClippingId) return true;
        const left = flag.start * zoomPxPerSec;
        const right = Math.max(left, flag.end * zoomPxPerSec);
        return right >= startPx && left <= endPx;
      });
    }
    const retainedIndex =
      focusedClippingId != null
        ? (clippingIndexById.get(focusedClippingId) ?? -1)
        : -1;
    return windowedIntervals(
      clippingFlags,
      flagStartOf,
      flagEndOf,
      startPx / zoomPxPerSec,
      endPx / zoomPxPerSec,
      (flag) => {
        const left = flag.start * zoomPxPerSec;
        const right = Math.max(left, flag.end * zoomPxPerSec);
        return right >= startPx && left <= endPx;
      },
      retainedIndex,
    );
  }, [
    clippingFlags,
    clippingIndexById,
    visibleRangePx,
    zoomPxPerSec,
    focusedClippingId,
  ]);
  const chaptersById = useMemo(() => {
    const map = new Map<string, ChapterMarker>();
    for (const c of chapters) {
      const id = chapterMarkerId(c);
      if (!map.has(id)) map.set(id, c);
    }
    return map;
  }, [chapters]);
  const socialClipsById = useMemo(() => {
    const map = new Map<string, SocialClipView>();
    for (const c of socialClips) {
      if (!map.has(c.id)) map.set(c.id, c);
    }
    return map;
  }, [socialClips]);
  const commentsById = useMemo(() => {
    const map = new Map<string, TimelineComment>();
    for (const c of comments) {
      if (!map.has(c.id)) map.set(c.id, c);
    }
    return map;
  }, [comments]);
  const onSelect = useStableCallback((id: string) => {
    const chapter = chaptersById.get(id);
    if (chapter) return onSelectChapter(chapter);
    const clip = socialClipsById.get(id);
    if (clip) return onSelectSocial(clip);
    const comment = commentsById.get(id);
    if (comment) onSelectComment(comment);
  });

  /** Whether the marker is still where it was picked up. Says so when an edit from elsewhere took it. */
  const stillThere = useStableCallback((move: HeldMove): boolean => {
    const { id, kind } = move.origin;
    const source = authoritativeMarkersById.get(id);
    if (sameSource(source, move.origin)) return true;
    if (move.delta !== 0 && !readOnly && !saving.current.has(id))
      useDawStore
        .getState()
        .announceStatus(toastCopy("markers.movedMeanwhile", kind));
    return false;
  });
  const commit = useStableCallback(async (move: HeldMove) => {
    const there = stillThere(move);
    saving.current.add(move.origin.id);
    try {
      if (readOnly || !there) return;
      const next = movedMarker(move.origin, move.grip, move.delta, duration);
      if (next.kind === "chapter" && next.start !== move.origin.start) {
        await onMoveChapter?.(
          { time: move.origin.start, title: next.title },
          next.start,
        );
      } else if (
        next.kind === "clip" &&
        (next.start !== move.origin.start ||
          next.end !== markerEnd(move.origin))
      ) {
        await onMoveSocial?.(next.id, next.start, next.end);
      }
    } finally {
      saving.current.delete(move.origin.id);
      setPreview((current) => (current === move ? null : current));
    }
  });

  const hitProps = useCallback(
    (id: string, grip: MarkerGrip) => {
      if (grip !== "move") return undefined;
      const marker = markersById.get(id);
      if (!marker) return undefined;
      return hitTargetProps(HIT_KIND[marker.kind], id, marker.start, {
        selected: selectedIdSet.has(id),
        ...(marker.kind === "comment" ? { detail: marker.author } : {}),
      });
    },
    [markersById, selectedIdSet],
  );

  const begin = useStableCallback((id: string, grip: MarkerGrip) => {
    const origin = authoritativeMarkersById.get(id);
    if (
      !origin ||
      (origin.kind === "chapter" && saving.current.has(id)) ||
      origin.kind === "comment" ||
      readOnly ||
      duration <= 0
    )
      return null;
    const move: HeldMove = {
      origin,
      grip,
      delta: 0,
    };
    held.current = move;
    return move;
  });
  const onDragStart = useCallback(
    (id: string, grip: MarkerGrip) => begin(id, grip) != null,
    [begin],
  );
  const onDrag = useCallback(
    (_id: string, _grip: MarkerGrip, drag: { delta: number }) => {
      const move = held.current;
      if (!move) return;
      let delta = drag.delta;
      if (move.origin.kind === "chapter") {
        const index = chapters.findIndex(
          (c) =>
            c.title === move.origin.title &&
            Math.abs(c.time - move.origin.start) < 1e-6,
        );
        delta =
          snapChapterTime(
            timed,
            index >= 0 ? String(index) : "",
            move.origin.start + drag.delta,
            duration,
          ) - move.origin.start;
      }
      const next = { ...move, delta };
      held.current = next;
      setPreview(next);
    },
    [chapters, timed, duration],
  );
  const finish = useStableCallback(
    (_id: string, _grip: MarkerGrip, committed: boolean) => {
      const move = held.current;
      held.current = null;
      if (!move) return;
      if (committed) {
        void commit(move);
        return;
      }
      stillThere(move);
      setPreview((current) => (current === move ? null : current));
    },
  );
  const onNudge = useCallback(
    (id: string, grip: MarkerGrip, seconds: number) => {
      const move = held.current ?? begin(id, grip);
      if (!move) return;
      const marker = movedMarker(
        move.origin,
        grip,
        move.delta + seconds,
        duration,
      );
      const delta =
        grip === "end"
          ? markerEnd(marker) - markerEnd(move.origin)
          : marker.start - move.origin.start;
      const next = { ...move, delta };
      held.current = next;
      setPreview(next);
    },
    [begin, duration],
  );
  const quiet = markers.length === 0 && clippingFlags.length === 0;

  return (
    <div
      className={quiet ? "marker-lane empty" : "marker-lane"}
      style={{ width }}
    >
      <MarkerLane
        markers={markers}
        authoritativeMarkers={authoritativeMarkers}
        start={0}
        pxPerSecond={zoomPxPerSec}
        width={width}
        duration={duration}
        selected={selected}
        readOnly={readOnly}
        anchorProps={LANE_ANCHOR}
        hitProps={hitProps}
        onSelect={onSelect}
        onDragStart={onDragStart}
        onDrag={onDrag}
        onDragEnd={finish}
        onNudge={onNudge}
        onNudgeEnd={finish}
        adding={addable ? adding : null}
        onAdd={addable ? onAdd : undefined}
        onAddCommit={addable ? onAddCommit : undefined}
        onAddCancel={addable ? onAddCancel : undefined}
        visibleRangePx={visibleRangePx}
      />
      {clippingFlags.length > 0 && (
        <div className="marker-row clipping" {...CLIPPING_ANCHOR}>
          {visibleClippingFlags.map((flag) => {
            const note = flag.truncated ? "; later clipping not recorded" : "";
            return (
              <button
                key={flag.id}
                type="button"
                className="clipping-marker"
                {...SPACE_PLAYS}
                style={{
                  left: flag.start * zoomPxPerSec,
                  width: Math.max(0, (flag.end - flag.start) * zoomPxPerSec),
                }}
                aria-label={`Clipping on ${flag.label} at ${formatTimeShort(flag.start)}${note}`}
                onFocus={() => {
                  if (visibleRangePx) setFocusedClippingId(flag.id);
                }}
                onBlur={() =>
                  setFocusedClippingId((current) =>
                    current === flag.id ? null : current,
                  )
                }
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectClipping?.(flag);
                }}
                {...tip(`Clipping on ${flag.label}${note}`)}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}

type LiveProps = Omit<
  MarkerLaneHostProps,
  "readOnly" | "onMoveChapter" | "onMoveSocial" | "onAddChapter"
>;

export function LiveMarkerLane(props: LiveProps) {
  const { projectPath, projectEpoch, chapterAddPending, setSelection } = useDaw(
    (s) => ({
      projectPath: s.projectPath,
      projectEpoch: s.projectEpoch,
      chapterAddPending: s.chapterAddPending,
      setSelection: s.setSelection,
    }),
  );
  const onMoveChapter = useCallback(
    async (chapter: ChapterMarker, nextTime: number) => {
      const store = useDawStore.getState();
      const chapters = timedChapters(store.project?.chapters ?? []);
      const index = chapters.findIndex(
        (c) =>
          c.title === chapter.title && Math.abs(c.at - chapter.time) < 1e-6,
      );
      const blocked =
        index >= 0 && chapterListSettled(store.projectPath)
          ? chapterEditRefusal(chapters, {
              id: String(index),
              at: nextTime,
              title: chapter.title,
            })
          : undefined;
      if (blocked) {
        store.announceStatus(blocked.message);
        setSelection(
          {
            kind: "chapter",
            id: chapter.title,
            time: chapter.time,
          },
          { shownOn: ["timeline"] },
        );
        return;
      }
      try {
        await updateChapter(
          projectPath,
          chapter.time,
          chapter.title,
          nextTime,
          chapter.title,
        );
      } catch (err) {
        if (useDawStore.getState().projectEpoch !== projectEpoch) return;
        if (isChapterRefusal(err))
          useDawStore.getState().announceStatus(err.message);
        else announceFailure("Move chapter", err);
        return;
      }
      if (useDawStore.getState().projectEpoch === projectEpoch) {
        setSelection(
          { kind: "chapter", id: chapter.title, time: nextTime },
          { shownOn: ["timeline"] },
        );
      }
    },
    [projectPath, projectEpoch, setSelection],
  );
  const onMoveSocial = useCallback(
    async (id: string, start: number, end: number) => {
      try {
        await updateSocialClip(projectPath, id, start, end);
      } catch (err) {
        if (useDawStore.getState().projectEpoch === projectEpoch)
          announceFailure("Move social clip", err);
        return;
      }
      if (useDawStore.getState().projectEpoch === projectEpoch)
        setSelection({ kind: "social", id }, { shownOn: ["timeline"] });
    },
    [projectPath, projectEpoch, setSelection],
  );
  const onAddChapter = useCallback(async (atTime: number, title: string) => {
    await runAndAnnounceRefusal(() =>
      executePointerCommand("edit.addChapter", { atTime, title }),
    );
  }, []);
  const viewWindow = useLaneViewportWindow(true, props.width);
  const visibleRangePx = useMemo(
    () =>
      props.visibleRangePx !== undefined
        ? props.visibleRangePx
        : viewWindow
          ? { startPx: viewWindow.leftPx, endPx: viewWindow.rightPx }
          : null,
    [props.visibleRangePx, viewWindow],
  );
  return (
    <MarkerLaneHost
      key={`${projectEpoch}:${projectPath}`}
      {...props}
      visibleRangePx={visibleRangePx}
      readOnly={isShareProjectKey(projectPath)}
      onMoveChapter={onMoveChapter}
      onMoveSocial={onMoveSocial}
      onAddChapter={chapterAddPending ? undefined : onAddChapter}
    />
  );
}
