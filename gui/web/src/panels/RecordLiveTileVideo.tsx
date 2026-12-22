import { useEffect, useRef } from "react";

/**
 * A peer's live camera inside their room tile (`VID-16`). Muted: their voice
 * already plays through the monitor mix, so the tile carries picture only.
 */
export function RecordLiveTileVideo({
  stream,
  name,
}: {
  readonly stream: MediaStream;
  readonly name: string;
}) {
  const ref = useRef<HTMLVideoElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.srcObject = stream;
    return () => {
      el.srcObject = null;
    };
  }, [stream]);
  return (
    <video
      ref={ref}
      className="record-live-tile-video"
      playsInline
      autoPlay
      muted
      aria-label={`${name}'s camera`}
    />
  );
}
