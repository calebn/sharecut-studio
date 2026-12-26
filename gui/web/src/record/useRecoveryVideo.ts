import { useCallback, useState } from "react";
import type { VideoCopyList } from "./keeper/videoCopies";
import { useCoverVideoCopies } from "./useCoverVideoCopies";
import { VIDEO_SEND_UNKNOWN } from "./videoSendStatus";

export type RecoveryVideo = "checking" | "none" | "unread" | "held";

function videoOf({ copies, complete }: VideoCopyList): RecoveryVideo {
  if (copies.length > 0) return "held";
  return complete ? "none" : "unread";
}

export function useRecoveryVideo(sessionId: string, participantId: string) {
  const read = useCoverVideoCopies(
    { sessionId, participantId },
    VIDEO_SEND_UNKNOWN,
    null,
  );
  const [video, setVideo] = useState<RecoveryVideo>("checking");
  const load = useCallback(
    async (signal: AbortSignal): Promise<VideoCopyList> => {
      const settle = (next: RecoveryVideo) => {
        if (signal.aborted) return;
        setVideo((was) => (was === "held" ? was : next));
      };
      if (!read) return { copies: [], sent: new Set(), complete: false };
      try {
        const list = await read(signal);
        settle(videoOf(list));
        return list;
      } catch (error) {
        settle("unread");
        throw error;
      }
    },
    [read],
  );
  return { load, video };
}
