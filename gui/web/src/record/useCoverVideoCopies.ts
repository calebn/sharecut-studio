import { useMemo } from "react";
import { listDeviceVideo, type VideoCopyList } from "./keeper/videoCopies";
import { openOpfsRoot } from "./keeper/videoKeeperWriterHelpers";
import type { KeeperIdentity } from "./useGuestRoom";

export function useCoverVideoCopies(
  identity: KeeperIdentity | null,
): ((signal: AbortSignal) => Promise<VideoCopyList>) | null {
  const sessionId = identity?.sessionId ?? null;
  const participantId = identity?.participantId ?? null;
  return useMemo(() => {
    if (sessionId === null || participantId === null) return null;
    return async (signal) => {
      const root = await openOpfsRoot();
      if (!root) return { copies: [], sent: new Set(), complete: true };
      return listDeviceVideo({
        root,
        sessionId,
        participantId,
        locks: navigator.locks ?? null,
        signal,
      });
    };
  }, [sessionId, participantId]);
}
