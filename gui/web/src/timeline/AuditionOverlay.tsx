import { tipUnless } from "../ui/tip";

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
  return (
    <div
      className={`audition-overlay ${className}`.trim()}
      style={{ left, width, height }}
      {...tipUnless(
        label ?? `${startSec.toFixed(1)}–${endSec.toFixed(1)}s`,
        label && width > 80 ? label : undefined,
      )}
    >
      {label && width > 80 && (
        <span className="audition-overlay-label">{label}</span>
      )}
    </div>
  );
}
