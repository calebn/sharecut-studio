import type { RoomPhase } from "../system/roomPhase";
import { isDiscardedCode, type SendEntry } from "./keeper/videoSendQueue";
import type { VideoPausedReason } from "./keeper/videoUploadPacer";

export type VideoSendPhase =
  "none" | "checking" | "waiting" | "sending" | "held" | "stopped" | "sent";

export type VideoSendSummary = {
  readonly phase: VideoSendPhase;
  readonly reason:
    | "audio"
    | "offline"
    | "no_bucket"
    | "no_direct"
    | "no_key"
    | "other"
    | "discarded"
    | "gone"
    | "open"
    | null;
  readonly totalBytes: number;
  readonly sentBytes: number;
  readonly percent: number;
  readonly unsentCount: number;
  readonly unplacedCount: number;
  readonly pageOnly: boolean;
  readonly onDevice: boolean;
  readonly inProject: boolean;
  readonly deviceCopy: "all" | "some" | "none";
  /** A copy was removed to keep recording, before the video was on the timeline, */
  readonly freedForRoom: boolean;
  /** and the host can't use what it got of one any more. */
  readonly freedLost: boolean;
};

export type VideoSendView = {
  readonly entries: readonly SendEntry[];
  readonly checking: boolean;
  /** `entries` holds all the video of theirs that this browser keeps on the device. */
  readonly readDisk: boolean;
};

export const NO_VIDEO_SEND: VideoSendSummary = {
  phase: "none",
  reason: null,
  totalBytes: 0,
  sentBytes: 0,
  percent: 0,
  unsentCount: 0,
  unplacedCount: 0,
  pageOnly: false,
  onDevice: false,
  inProject: false,
  deviceCopy: "all",
  freedForRoom: false,
  freedLost: false,
};

export const VIDEO_SEND_UNKNOWN: VideoSendSummary = {
  ...NO_VIDEO_SEND,
  phase: "checking",
};

const HELD_FOR = ["no_bucket", "no_key", "no_direct"] as const;

const isDiscarded = (entry: SendEntry): boolean =>
  entry.state === "stopped" && isDiscardedCode(entry.code);

/** What the host says of the copies removed before they were on the timeline. */
const freedParts = (entries: readonly SendEntry[]) =>
  entries.flatMap((entry) =>
    entry.state === "sent" && entry.device === "removed" && !entry.landed
      ? [entry.host]
      : [],
  );

function phaseOf(
  { entries, checking }: VideoSendView,
  paused: VideoPausedReason | null,
): Pick<VideoSendSummary, "phase" | "reason"> {
  const has = (state: SendEntry["state"]) =>
    entries.some((entry) => entry.state === state);
  if (has("queued")) {
    if (paused === "offline") return { phase: "waiting", reason: "offline" };
    if (paused === "high_priority_active") {
      return { phase: "waiting", reason: "audio" };
    }
    return { phase: "sending", reason: null };
  }
  if (has("held")) {
    const reason = HELD_FOR.find((why) =>
      entries.some((e) => e.state === "held" && e.reason === why),
    );
    return { phase: "held", reason: reason ?? "other" };
  }
  if (entries.some((e) => e.state === "stopped" && !isDiscarded(e))) {
    return { phase: "stopped", reason: null };
  }
  if (has("open")) return { phase: "sending", reason: "open" };
  if (checking) return { phase: "checking", reason: null };
  if (has("stopped") || freedParts(entries).includes("discarded")) {
    return { phase: "stopped", reason: "discarded" };
  }
  return { phase: has("sent") ? "sent" : "none", reason: null };
}

function keptOf(
  entries: readonly SendEntry[],
): Pick<
  VideoSendSummary,
  "inProject" | "deviceCopy" | "freedForRoom" | "freedLost"
> {
  const sent = entries.filter((entry) => entry.state === "sent");
  const removed = sent.filter((entry) => entry.device === "removed").length;
  return {
    inProject:
      entries.length > 0 &&
      sent.length === entries.length &&
      sent.every((entry) => entry.kept),
    deviceCopy:
      removed === 0 ? "all" : removed === sent.length ? "none" : "some",
    freedForRoom: freedParts(entries).includes("has"),
    freedLost: freedParts(entries).includes("lost"),
  };
}

export function videoSendSummary(
  view: VideoSendView | null,
  paused: VideoPausedReason | null,
): VideoSendSummary {
  if (!view) return NO_VIDEO_SEND;
  let totalBytes = 0;
  let sentBytes = 0;
  let unsentCount = 0;
  let unplacedCount = 0;
  let pageOnly = false;
  let onDevice = false;
  for (const entry of view.entries) {
    if (entry.state === "sent") {
      totalBytes += entry.bytes;
      sentBytes += entry.bytes;
      if (entry.unplaced && entry.durable) unplacedCount += 1;
      continue;
    }
    if (entry.state === "queued" || entry.state === "held") {
      totalBytes += entry.bytes;
      sentBytes += entry.storedBytes;
    }
    if (isDiscarded(entry)) continue;
    unsentCount += 1;
    pageOnly ||= !entry.durable;
    onDevice ||= entry.durable;
  }
  const percent =
    totalBytes > 0
      ? Math.min(99, Math.floor((sentBytes * 100) / totalBytes))
      : 0;
  return {
    ...phaseOf(view, paused),
    totalBytes,
    sentBytes,
    percent,
    unsentCount,
    unplacedCount,
    pageOnly,
    onDevice,
    ...keptOf(view.entries),
  };
}

const stillTrying = (reason: VideoSendSummary["reason"]): boolean =>
  reason === "other" || reason === "no_direct" || reason === "no_key";

export function parkedVideoSend(summary: VideoSendSummary): VideoSendSummary {
  if (summary.phase === "checking") return summary;
  if (summary.pageOnly) return { ...summary, phase: "held", reason: "gone" };
  const { phase, reason } = summary;
  if (phase === "waiting" || phase === "sending" || stillTrying(reason)) {
    return { ...summary, phase: "held", reason: null };
  }
  return summary;
}

export function videoAllowsClose({
  phase,
  reason,
  unplacedCount,
}: VideoSendSummary): boolean {
  if (unplacedCount > 0) return false;
  return (
    phase === "none" ||
    phase === "sent" ||
    (phase === "stopped" && reason === "discarded")
  );
}

export function videoRoomPhase(
  phase: RoomPhase,
  summary: VideoSendSummary,
): RoomPhase {
  if (phase.kind !== "saved" || videoAllowsClose(summary)) return phase;
  if (summary.phase === "sending" || summary.phase === "waiting") {
    return {
      kind: "saving",
      savedPeople: 0,
      totalPeople: 1,
      percent: summary.percent,
    };
  }
  return { kind: "recording-ended" };
}

export function asksBeforeLeave(summary: VideoSendSummary): boolean {
  if (summary.reason === "gone") return false;
  return (
    summary.phase === "sending" ||
    summary.phase === "waiting" ||
    (summary.phase === "held" && stillTrying(summary.reason)) ||
    summary.pageOnly
  );
}

export function videoUnplacedLine({
  unplacedCount,
}: VideoSendSummary): string | undefined {
  return unplacedCount > 0
    ? "Video not in the project yet · still on this device"
    : undefined;
}

export function videoDockLine(
  summary: VideoSendSummary,
  host: string,
): string | undefined {
  const { phase, reason, percent, pageOnly } = summary;
  const unplaced = videoUnplacedLine(summary);
  if (reason === "discarded") return unplaced;
  if (reason === "gone") return undefined;
  switch (phase) {
    case "sending":
    case "waiting":
      return reason === "offline"
        ? "Video not sent yet · keep this page open"
        : `Saving video · ${percent}% · keep this page open`;
    case "held":
      if (pageOnly) return "Video only on this page · keep it open";
      return reason === "no_bucket"
        ? "Video not sent · still on this device"
        : "Video not sent yet · keep this page open";
    case "stopped":
      return `${pageOnly ? "Video only on this page" : "Video couldn't be sent"} · let ${host || "the host"} know`;
    case "none":
    case "checking":
    case "sent":
      return unplaced;
  }
}

const CLOSE_PAGE = "You can close this page.";
const SENTENCE_END = /[.!?…]$/;

export function videoCover<T extends { readonly children?: unknown }>(
  cover: T,
  summary: VideoSendSummary,
  host: string,
  audioSaved: boolean,
): T {
  if (videoAllowsClose(summary)) return cover;
  const text = typeof cover.children === "string" ? cover.children : "";
  const kept = text.replace(CLOSE_PAGE, "").trim();
  const rest = kept && !SENTENCE_END.test(kept) ? `${kept}.` : kept;
  if (summary.unsentCount === 0) {
    const line =
      summary.unplacedCount > 0
        ? "Some of your video was sent but isn't in the project yet. It is still on this device."
        : "We couldn't check whether all your video was sent.";
    const lead =
      audioSaved && summary.unplacedCount > 0
        ? `Your audio is saved to ${host}'s project.`
        : rest;
    return {
      ...cover,
      children: lead ? `${lead} ${line}` : line,
    };
  }
  const video = summary.pageOnly
    ? "Some of your video wasn't sent and is gone."
    : "Some of your video is still on this device and hasn't been sent.";
  const lead = audioSaved ? `Your audio is saved to ${host}'s project.` : rest;
  return { ...cover, children: lead ? `${lead} ${video}` : video };
}
