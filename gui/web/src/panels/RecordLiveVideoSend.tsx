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
  if (copy === null) return null;
  return (
    <>
      <p className="record-live-video-meta" role={quiet ? undefined : "status"}>
        {copy}
      </p>
      {summary.phase === "held" && onRetry ? (
        <div className="record-live-video-row">
          <Button onClick={onRetry}>Try again</Button>
        </div>
      ) : null}
    </>
  );
}
