import { useMemo } from "react";
import { listDeviceVideo, type VideoCopyList } from "./keeper/videoCopies";
import {
  hasBrowserOpfsDirectory,
  openOpfsRoot,
} from "./keeper/videoKeeperWriterHelpers";
import type { KeeperIdentity } from "./useGuestRoom";
import type { VideoSendSummary } from "./videoSendStatus";

export function useCoverVideoCopies(
  identity: Pick<KeeperIdentity, "sessionId" | "participantId"> | null,
  { phase, onDevice }: VideoSendSummary,
): ((signal: AbortSignal) => Promise<VideoCopyList>) | null {
  const sessionId = identity?.sessionId ?? null;
  const participantId = identity?.participantId ?? null;
  const mayBeOnDevice = onDevice || phase === "checking";
  return useMemo(() => {
    if (sessionId === null || participantId === null) return null;
    return async (signal) => {
      const root = await openOpfsRoot();
      if (!root) {
        const refused = hasBrowserOpfsDirectory();
        return {
          copies: [],
          sent: new Set(),
          complete: !(refused && mayBeOnDevice),
        };
      }
      return listDeviceVideo({
        root,
        sessionId,
        participantId,
        locks: navigator.locks ?? null,
        signal,
      });
    };
  }, [sessionId, participantId, mayBeOnDevice]);
}
