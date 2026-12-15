import { useLayoutEffect, useRef } from "react";
import { timelineTestIds } from "../../timeline/selectors";
import { makeRemProbe, rootFontPx } from "../../ui/rootFont";
import { useResizeObserver } from "../../ui/useResizeObserver";

export const LARGE_TEXT_LAYOUT_PX = 24;

const LANE = `[data-testid="${timelineTestIds.lane}"]`;

function laneRects(workspace: HTMLElement): DOMRect[] {
  return Array.from(workspace.querySelectorAll(LANE)).map((lane) =>
    lane.getBoundingClientRect(),
  );
}

export function cornerCoversLane(workspace: HTMLElement): boolean {
  const corner = workspace.querySelector(".edit-corner");
  if (!corner) return false;
  const box = corner.getBoundingClientRect();
  return laneRects(workspace).some(
    (rect) =>
      box.left < rect.right &&
      box.right > rect.left &&
      box.top < rect.bottom &&
      box.bottom > rect.top,
  );
}

export function roomUnderLanes(workspace: HTMLElement): boolean {
  const corner = workspace.querySelector(".edit-corner");
  const lanes = laneRects(workspace);
  if (!corner || lanes.length === 0) return false;
  const box = corner.getBoundingClientRect();
  return box.top - Math.max(...lanes.map((rect) => rect.bottom)) >= box.height;
}

export function applyLargeTextLayout(workspace: HTMLElement): void {
  if (rootFontPx() < LARGE_TEXT_LAYOUT_PX) {
    workspace.removeAttribute("data-text");
    workspace.removeAttribute("data-corner");
    return;
  }
  workspace.setAttribute("data-text", "large");
  const below = workspace.dataset.corner === "below";
  const stay = below ? !roomUnderLanes(workspace) : cornerCoversLane(workspace);
  if (stay) workspace.setAttribute("data-corner", "below");
  else workspace.removeAttribute("data-corner");
}

export function useLargeTextLayout(workspace: HTMLElement | null): void {
  const probe = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    if (!workspace) return;
    const el = makeRemProbe();
    probe.current = el;
    workspace.appendChild(el);
    return () => {
      el.remove();
      probe.current = null;
    };
  }, [workspace]);
  useResizeObserver(
    () => {
      if (!workspace) return null;
      return [
        workspace,
        ...(probe.current ? [probe.current] : []),
        ...Array.from(workspace.querySelectorAll(`.edit-corner, ${LANE}`)),
      ];
    },
    () => {
      if (workspace) applyLargeTextLayout(workspace);
    },
    workspace !== null,
  );
}
