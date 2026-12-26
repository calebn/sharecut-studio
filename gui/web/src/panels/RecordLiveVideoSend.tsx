import type { VideoSendSummary } from "../record";
import { Button } from "../ui";
import { videoSendRowCopy } from "./videoSendCopy";

export function RecordLiveVideoSend({
  summary,
  takeLive,
  onRetry,
  quiet = false,
}: {
  readonly summary: VideoSendSummary;
  readonly takeLive: boolean;
  readonly onRetry?: () => void;
  readonly quiet?: boolean;
}) {
  const copy = videoSendRowCopy(summary, takeLive);
  const spoken = copy !== null && !quiet;
  return (
    <>
      <p
        className={spoken ? "record-live-video-meta" : "sr-only"}
        role="status"
      >
        {spoken ? copy : null}
      </p>
      {copy !== null && quiet ? (
        <p className="record-live-video-meta">{copy}</p>
      ) : null}
      {summary.phase === "held" && onRetry ? (
        <div className="record-live-video-row">
          <Button onClick={onRetry}>Try again</Button>
        </div>
      ) : null}
    </>
  );
}
