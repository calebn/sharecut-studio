interface AuditionOverlayProps {
  className?: string;
  startSec: number;
  endSec: number;
  zoomPxPerSec: number;
  height: number;
  label?: string | null;
}

export function AuditionOverlay({
  className = "",
  startSec,
  endSec,
  zoomPxPerSec,
  height,
  label,
}: AuditionOverlayProps) {
  const left = startSec * zoomPxPerSec;
  const width = Math.max(3, (endSec - startSec) * zoomPxPerSec);
  const shown = width > 80 ? label : null;
  return (
    <div
      className={`audition-overlay ${className}`.trim()}
      style={{ left, width, height }}
      {...(!shown && {
        role: "img",
        "aria-label": label ?? `${startSec.toFixed(1)}–${endSec.toFixed(1)}s`,
      })}
    >
      {shown && <span className="audition-overlay-label">{shown}</span>}
    </div>
  );
}
