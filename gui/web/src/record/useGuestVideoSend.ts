import { useLayoutEffect, useState } from "react";
import type { RoomPhase } from "../system/roomPhase";
import type { RoomSaving } from "../system/roomTileModel";
import { type OwnTakeOutcome, ownSaving } from "./guestTakeOutcome";
import { UNSENT_RECORDING_TEXT } from "./LeaveUnsentDialog";
import {
  asksBeforeLeave,
  NO_VIDEO_SEND,
  VIDEO_SEND_UNKNOWN,
  type VideoSendSummary,
} from "./videoSendStatus";

const VIDEO_UNSENT_TEXT =
  "Some of your video is still on this device. The host doesn’t have it yet.";
const VIDEO_PAGE_ONLY_TEXT =
  "Some of your video is only on this page. It will be lost if you leave.";

export function useGuestVideoSend({
  sends,
  onAir,
}: {
  sends: boolean;
  onAir: boolean;
}): {
  summary: VideoSendSummary;
  asks: boolean;
  onSendSummary: (summary: VideoSendSummary) => void;
} {
  const [reported, setReported] = useState<VideoSendSummary | null>(null);
  const summary = reported ?? (sends ? VIDEO_SEND_UNKNOWN : NO_VIDEO_SEND);
  const unsent = asksBeforeLeave(summary);
  const unloadAsks = unsent && !onAir;
  useLayoutEffect(() => {
    if (!unloadAsks) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [unloadAsks]);
  return {
    summary,
    asks: unsent && (!onAir || summary.pageOnly),
    onSendSummary: setReported,
  };
}

export function videoLeaveWords(
  ask: "audio" | "video" | null,
  pageOnly: boolean,
): { text?: string; leaveLabel?: string } {
  if (ask === "video") {
    return {
      text: pageOnly ? VIDEO_PAGE_ONLY_TEXT : VIDEO_UNSENT_TEXT,
      leaveLabel: "Leave anyway",
    };
  }
  return pageOnly
    ? {
        text: `${UNSENT_RECORDING_TEXT} ${VIDEO_PAGE_ONLY_TEXT}`,
        leaveLabel: "Leave anyway",
      }
    : {};
}

export function ownTileSaving(
  outcome: OwnTakeOutcome | null,
  phase: RoomPhase,
  roomPhase: RoomPhase,
  videoPercent: number,
): RoomSaving | null {
  if (roomPhase === phase) {
    return ownSaving(outcome);
  }
  return roomPhase.kind === "saving"
    ? { done: videoPercent, total: 100 }
    : null;
}
