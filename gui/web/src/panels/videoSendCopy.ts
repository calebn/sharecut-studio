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

export function videoSendRowCopy(
  summary: VideoSendSummary,
  takeLive: boolean,
): string | null {
  const { phase, reason, totalBytes, sentBytes, pageOnly } = summary;
  const settled = phase === "sent" || reason === "discarded";
  if (settled && summary.unplacedCount > 0) {
    return "Some of your video was sent but isn't in the project yet. It is still on this device.";
  }
  if (settled && !takeLive && summary.freedLost) {
    return "Some of your video is no longer on the host's computer as you sent it, and this device removed its copy to make room. Let the host know.";
  }
  switch (phase) {
    case "sending":
      if (reason === "open" && takeLive) return null;
      return totalBytes > 0 && reason !== "open"
        ? `Sending your video: ${formatByteCount(sentBytes)} of ${formatByteCount(totalBytes)}. Keep this page open.`
        : "Sending your video. Keep this page open.";
    case "waiting":
      return reason === "offline"
        ? "Your video sends when you're back online."
        : "Your video sends after your audio.";
    case "sent":
      if (!takeLive && !summary.inProject && summary.freedForRoom) {
        return summary.deviceCopy === "none"
          ? "The host's computer has your video, so it no longer takes up space on this device."
          : "Your video has been sent. The host's computer has it, so some of it no longer takes up space on this device.";
      }
      if (!summary.inProject) return "Your video has been sent.";
      return summary.deviceCopy === "none"
        ? "Your video is in the project. The copy on this device was removed to free space."
        : "Your video is in the project.";
    case "held":
      if (pageOnly) {
        return "Some video hasn't been sent yet. It is only on this page, so keep it open.";
      }
      if (reason === "no_direct") {
        return "Your video can't reach the host's computer over this connection yet. It is still on this device, and we'll keep trying while this page is open. Another network may work.";
      }
      if (reason === "no_key") {
        return "Your video can't be sent yet, because this page doesn't have the room's encryption keys. It is still on this device, and we'll keep trying while this page is open.";
      }
      return reason === "no_bucket"
        ? "The host's computer can't take video right now. Your video is still on this device."
        : "Some video hasn't been sent yet. It is still on this device, and we'll keep trying while this page is open.";
    case "stopped":
      if (reason === "discarded") {
        return "The host discarded this take, so its video won't be added to the project.";
      }
      return pageOnly
        ? "Some video couldn't be sent. It is only on this page. Let the host know."
        : "Some video couldn't be sent. It is still on this device. Let the host know.";
    case "none":
    case "checking":
      return null;
  }
}
