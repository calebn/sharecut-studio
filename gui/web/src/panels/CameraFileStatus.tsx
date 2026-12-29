import { useId } from "react";
import type { VideoCameraMediaResponse } from "../api";
import { Button, Pill } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  proposedPlaceLine,
  rotationBadgeLabel,
  syncSummaryLabel,
} from "./videoIngestLabels";

/** What is to know of a camera file, and the place that its timecode suggests. */
export function CameraFileStatus({
  media,
  name,
  busy,
  onUsePlace,
}: {
  readonly media: VideoCameraMediaResponse;
  /** The file, with whose it is. */
  readonly name: string;
  readonly busy: boolean;
  readonly onUsePlace: () => void;
}) {
  const rotationBadge = rotationBadgeLabel(media);
  const proposed = proposedPlaceLine(media);
  const lineId = useId();
  return (
    <>
      {media.file_state === "missing" ? (
        <Pill tone="warning">Can't find this file</Pill>
      ) : media.file_state === "changed" ? (
        <Pill tone="warning">Changed on disk</Pill>
      ) : media.file_state === "released" ? (
        <Pill tone="neutral">In your bucket</Pill>
      ) : null}
      <Pill tone={media.synced ? "ok" : "warning"}>
        {syncSummaryLabel(media)}
      </Pill>
      {rotationBadge ? <Pill tone="neutral">{rotationBadge}</Pill> : null}
      {proposed ? (
        <>
          <span id={lineId} className="video-ingest-meta">
            {proposed}
          </span>
          <Button
            aria-label={`Use this place for ${name}`}
            aria-describedby={lineId}
            disabledReason={busy ? BUSY_REASON : undefined}
            onClick={onUsePlace}
          >
            Use this place
          </Button>
        </>
      ) : null}
    </>
  );
}
