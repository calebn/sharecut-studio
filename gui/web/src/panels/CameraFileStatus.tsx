import type { VideoCameraMediaResponse } from "../api";
import { Button, Pill } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { rotationBadgeLabel, syncSummaryLabel } from "./videoIngestLabels";

/** What is to know of a camera file, and the button for a place that nothing confirms. */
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
      {media.start_to_check_sec != null ? (
        <Button
          aria-label={`Use this place for ${name}`}
          disabledReason={busy ? BUSY_REASON : undefined}
          onClick={onUsePlace}
        >
          Use this place
        </Button>
      ) : null}
    </>
  );
}
