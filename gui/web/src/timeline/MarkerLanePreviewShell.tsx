import { type CSSProperties, type ReactNode, useRef } from "react";
import { useRem } from "../system/useRem";
import { markerRowHeight } from "../utils/layout";
import { type MarkerRows, markerLaneHeight } from "./timelineMetrics";

/** Wraps marker story previews in `.timeline-area` with root-font-scaled marker vars. */
export function MarkerLanePreviewShell({
  label,
  rows,
  children,
}: {
  label: string;
  rows: MarkerRows;
  children: ReactNode;
}) {
  const hostRef = useRef<HTMLElement>(null);
  const remPx = useRem(hostRef);
  return (
    <main
      ref={hostRef}
      className="timeline-area"
      aria-label={label}
      style={
        {
          "--marker-row-height": `${markerRowHeight(remPx)}px`,
          "--marker-lane-height": `${markerLaneHeight(rows, remPx)}px`,
        } as CSSProperties
      }
    >
      {children}
    </main>
  );
}
