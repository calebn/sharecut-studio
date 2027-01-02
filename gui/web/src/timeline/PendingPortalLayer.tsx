import { type RefObject, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTriggerEffect } from "../hooks/useTriggerEffect";
import { useDawStore } from "../state/dawStore";
import { useResizeObserver } from "../ui/useResizeObserver";
import { floatBounds, viewportPosition } from "./pendingOverlayViewport";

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
  needsCoarseHeight,
  onMeasure,
}: {
  regionRef: RefObject<HTMLDivElement | null>;
  left: number;
  width: number;
  labelInPortal: boolean;
  selected: boolean;
  needsCoarseHeight: boolean;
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
  }, [
    regionRef,
    labelInPortal,
    selected,
    left,
    width,
    needsCoarseHeight,
    onMeasure,
  ]);
  return <PendingInspectorSync onSync={() => scheduleRef.current?.()} />;
}

/** Floating portal label and coarse-handle height observer for active pending edits. */
export function PendingPortalLayer({
  regionRef,
  left,
  width,
  labelInPortal,
  selected,
  regionLabel,
  onCoarseHeight,
}: {
  regionRef: RefObject<HTMLDivElement | null>;
  left: number;
  width: number;
  labelInPortal: boolean;
  selected: boolean;
  regionLabel: string;
  onCoarseHeight?: (heightPx: number) => void;
}) {
  const [portalPosition, setPortalPosition] = useState({ left: 0, top: 0 });
  const [portalReady, setPortalReady] = useState(false);
  const onCoarseHeightRef = useRef(onCoarseHeight);
  onCoarseHeightRef.current = onCoarseHeight;
  const handleMeasure = useMemo(
    () => (heightPx: number, pos: { left: number; top: number }) => {
      onCoarseHeightRef.current?.(heightPx);
      setPortalPosition(pos);
      setPortalReady(true);
    },
    [],
  );
  return (
    <>
      <PendingLabelPortalEffects
        regionRef={regionRef}
        left={left}
        width={width}
        labelInPortal={labelInPortal}
        selected={selected}
        needsCoarseHeight={Boolean(onCoarseHeight)}
        onMeasure={handleMeasure}
      />
      {labelInPortal && portalReady && typeof document !== "undefined"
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
        : null}
    </>
  );
}
