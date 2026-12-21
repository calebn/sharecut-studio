import { type RefObject, useLayoutEffect } from "react";
import type { ShellBreakpoint } from "../../state/types";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { useRafSchedule } from "./useRafSchedule";

const HEADER_BOUNDARY_VAR = "--frame-header-end";

function setRootHeaderBoundary(
  root: HTMLElement | undefined,
  nextValue: string | null,
): void {
  if (!root) return;
  if (nextValue === null) {
    if (root.style.getPropertyValue(HEADER_BOUNDARY_VAR) !== "") {
      root.style.removeProperty(HEADER_BOUNDARY_VAR);
    }
    return;
  }
  if (root.style.getPropertyValue(HEADER_BOUNDARY_VAR) !== nextValue) {
    root.style.setProperty(HEADER_BOUNDARY_VAR, nextValue);
  }
}

export function useFrameHeaderBoundary(
  frameRef: RefObject<HTMLDivElement | null>,
  shell: ShellBreakpoint,
): void {
  const getHeader = () =>
    frameRef.current?.querySelector<HTMLElement>(
      ":scope > .stage-frame-header",
    ) ?? null;

  const measure = () => {
    const frame = frameRef.current;
    const header = getHeader();
    const root = frame?.ownerDocument.documentElement;
    if (!frame || !header || !root || shell !== "phone") {
      setRootHeaderBoundary(root, null);
      return;
    }

    const frameRect = frame.getBoundingClientRect();
    const headerRect = header.getBoundingClientRect();
    const inset = headerRect.bottom - frameRect.top;
    if (
      frameRect.width <= 0 ||
      frameRect.height <= 0 ||
      headerRect.width <= 0 ||
      headerRect.height <= 0 ||
      !Number.isFinite(inset) ||
      inset < 0
    ) {
      setRootHeaderBoundary(root, null);
      return;
    }

    setRootHeaderBoundary(root, `${inset}px`);
  };

  const { schedule, cancel } = useRafSchedule(measure);
  useResizeObserver([frameRef, getHeader], schedule, shell === "phone");

  useLayoutEffect(() => {
    cancel();
    measure();
  });

  useLayoutEffect(
    () => () => {
      cancel();
      setRootHeaderBoundary(document.documentElement, null);
    },
    [cancel],
  );
}
