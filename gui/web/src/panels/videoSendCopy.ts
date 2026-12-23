import type { VideoSendSummary } from "../record";

export function formatByteCount(bytes: number): string {
  if (bytes >= 1_073_741_824) {
    return `${(bytes / 1_073_741_824).toFixed(1)} GiB`;
  }
  if (bytes >= 1_048_576) {
    return `${(bytes / 1_048_576).toFixed(1)} MiB`;
  }
  if (bytes >= 1024) {
    return `${Math.round(bytes / 1024)} KiB`;
  }
  return `${String(bytes)} B`;
}

function sendCopy(
  { phase, reason, totalBytes, sentBytes, pageOnly }: VideoSendSummary,
  onlyOpen: boolean,
): string | null {
  switch (phase) {
    case "sending":
      if (onlyOpen) return null;
      return totalBytes > 0
        ? `Sending your video: ${formatByteCount(sentBytes)} of ${formatByteCount(totalBytes)}. Keep this page open.`
        : "Sending your video. Keep this page open.";
    case "waiting":
      return reason === "offline"
        ? "Your video sends when you're back online."
        : "Your video sends after your audio.";
    case "sent":
      return "Your video has been sent.";
    case "held":
      if (pageOnly) {
        return "Some video hasn't been sent yet. It is only on this page, so keep it open.";
      }
      return reason === "no_bucket"
        ? "The host's computer isn't set up to receive video yet. Your video is still on this device."
        : "Some video hasn't been sent yet. It is still on this device, and we'll keep trying while this page is open.";
    case "stopped":
      if (reason === "discarded") {
        return "The host discarded this take, so its video wasn't sent.";
      }
      return pageOnly
        ? "Some video couldn't be sent. It is only on this page. Let the host know."
        : "Some video couldn't be sent. It is still on this device. Let the host know.";
    case "none":
    case "checking":
      return null;
  }
}

export function videoSendRowCopy(
  summary: VideoSendSummary,
  takeLive: boolean,
): string | null {
  const onlyOpen =
    takeLive && summary.totalBytes === 0 && summary.unsentCount === 1;
  return sendCopy(summary, onlyOpen);
}
