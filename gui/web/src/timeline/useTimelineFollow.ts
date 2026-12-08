import { useEffect, useLayoutEffect, useRef } from "react";
import { seekToSelectionStart } from "../commands/seek";
import { revealLane } from "../commands/timelineReveal";
import { selectionLaneId, selectionRevealSpan } from "../edit/editSelection";
import { useDawStore } from "../state/dawStore";
import { linkedRevealRegistry } from "../state/linkedRevealRegistry";
import type { DawStore } from "../state/types";
import { revealOffset } from "../utils/linkedReveal";
import {
  followMarginPx,
  followPageTarget,
  isPlayheadOffscreen,
  revealTargetPx,
} from "../utils/timelineFollow";
import {
  fixedLineOffsetPx,
  SCROLL_SYNC_EPS_PX,
  timelineCanvasSize,
} from "../utils/timelineViewport";
import type { ScrollBinding } from "./useFixedPlayheadScroll";

type Props = Readonly<{
  binding: ScrollBinding;
  sessionSec: number;
}>;

type Mover = Pick<ScrollBinding, "writeScroll" | "leadPx">;

function moveScrollTo(
  { writeScroll, leadPx }: Mover,
  el: HTMLElement,
  target: number,
): boolean {
  const before = el.scrollLeft;
  writeScroll(el, target, leadPx);
  useDawStore.getState().setScrollLeft(target);
  return Math.abs(el.scrollLeft - before) > SCROLL_SYNC_EPS_PX;
}

export function revealPlayhead(
  binding: Mover,
  el: HTMLElement,
  view: { viewportPx: number; canvasWidthPx: number },
): boolean {
  const { playheadSec, zoomPxPerSec } = useDawStore.getState();
  return moveScrollTo(
    binding,
    el,
    revealTargetPx({ playheadSec, zoomPxPerSec, ...view }),
  );
}

/**
 * Writes go through `writeScroll` and land at once, so the echo check can tell
 * them from a person's scroll: the timeline scroller must never get
 * `scroll-behavior: smooth`.
 */
export function TimelineFollow({ binding, sessionSec }: Props) {
  const latest = useRef({ binding, sessionSec });
  useLayoutEffect(() => {
    latest.current = { binding, sessionSec };
  });
  const { fixedPlayhead, timeViewportPx } = binding;
  const scriptFocus = useDawStore((s) => s.scriptFocus);
  const retry = useRef<(() => void) | null>(null);
  useEffect(() => {
    retry.current?.();
  }, [timeViewportPx, scriptFocus]);
  useEffect(() => {
    retry.current = null;
    if (fixedPlayhead) {
      const s = useDawStore.getState();
      const el = latest.current.binding.scrollRef.current;
      const request = linkedRevealRegistry.take(
        "timeline",
        s,
        el !== null,
        performance.now(),
      );
      if (!request || request.subject !== "selection" || s.isPlaying) return;
      const { project, playheadSec, zoomPxPerSec, scrollLeft } = s;
      const span = project && selectionRevealSpan(request.selection, project);
      if (!project || !span) return;
      const viewportPx = latest.current.binding.timeViewportPx;
      const lineX = fixedLineOffsetPx(
        playheadSec,
        zoomPxPerSec,
        scrollLeft,
        viewportPx,
      );
      const first = playheadSec - lineX / zoomPxPerSec;
      const last = playheadSec + (viewportPx - lineX) / zoomPxPerSec;
      if (span.start >= first && span.start <= last) return;
      void seekToSelectionStart(request.selection, project);
      return;
    }
    useDawStore.getState().setTimelineFollowPlayhead(true);
    const canvasWidth = (zoomPxPerSec: number) => {
      const { binding: current, sessionSec: session } = latest.current;
      return timelineCanvasSize(session, zoomPxPerSec, current.timeViewportPx)
        .widthPx;
    };
    const moveTo = (target: number) => {
      const { binding: current } = latest.current;
      const el = current.scrollRef.current;
      if (!el) {
        return;
      }
      moveScrollTo(current, el, target);
    };
    const reveal = (s: DawStore) => {
      const { binding: current } = latest.current;
      const el = current.scrollRef.current;
      const viewportPx = current.timeViewportPx;
      if (
        el &&
        isPlayheadOffscreen({
          playheadSec: s.playheadSec,
          zoomPxPerSec: s.zoomPxPerSec,
          viewportPx,
          scrollPx: s.scrollLeft,
        })
      ) {
        revealPlayhead(current, el, {
          viewportPx,
          canvasWidthPx: canvasWidth(s.zoomPxPerSec),
        });
      }
    };
    const revealLinked = (s: DawStore): boolean => {
      const { binding: current } = latest.current;
      const el = current.scrollRef.current;
      const viewportPx = current.timeViewportPx;
      const request = linkedRevealRegistry.take(
        "timeline",
        s,
        el !== null && el.isConnected && el.clientWidth > 0 && viewportPx > 0,
        performance.now(),
      );
      if (!request || !el) return false;
      const { project, zoomPxPerSec } = s;
      const span =
        request.subject === "playhead"
          ? { start: s.playheadSec, end: s.playheadSec }
          : ((project && selectionRevealSpan(request.selection, project)) ??
            (request.seekSec === null
              ? null
              : { start: request.seekSec, end: request.seekSec }));
      if (span) {
        const target = revealOffset({
          viewStart: s.scrollLeft,
          viewSize: viewportPx,
          contentSize: canvasWidth(zoomPxPerSec),
          spanStart: span.start * zoomPxPerSec,
          spanEnd: span.end * zoomPxPerSec,
          inset: followMarginPx(viewportPx),
        });
        if (target !== null) moveTo(target);
      }
      const lane =
        request.subject === "selection" && project
          ? selectionLaneId(request.selection, project)
          : null;
      if (lane) revealLane(lane, current.writeScrollTop);
      return true;
    };
    retry.current = () => {
      revealLinked(useDawStore.getState());
    };
    retry.current();
    return useDawStore.subscribe((s, prev) => {
      if (s.linkedReveal !== prev.linkedReveal) {
        if (revealLinked(s)) return;
      }
      if (s.followingClientId) {
        return;
      }
      if (
        !s.isPlaying &&
        s.timelineFollowPlayhead &&
        s.linkedReveal === prev.linkedReveal &&
        s.playheadSeekRevision !== prev.playheadSeekRevision
      ) {
        reveal(s);
        return;
      }
      if (!s.isPlaying) {
        return;
      }
      if (!prev.isPlaying) {
        s.setTimelineFollowPlayhead(true);
        reveal(s);
        return;
      }
      if (s.playheadSeekRevision !== prev.playheadSeekRevision) {
        reveal(s);
        return;
      }
      if (
        !s.timelineFollowPlayhead ||
        (s.playheadSec === prev.playheadSec &&
          s.zoomPxPerSec === prev.zoomPxPerSec)
      ) {
        return;
      }
      const target = followPageTarget({
        playheadSec: s.playheadSec,
        zoomPxPerSec: s.zoomPxPerSec,
        viewportPx: latest.current.binding.timeViewportPx,
        canvasWidthPx: canvasWidth(s.zoomPxPerSec),
        scrollPx: s.scrollLeft,
      });
      if (target !== null) {
        moveTo(target);
      }
    });
  }, [fixedPlayhead]);
  return null;
}
