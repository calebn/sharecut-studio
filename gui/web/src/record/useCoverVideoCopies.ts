import { useCallback, useMemo, useState } from "react";
import {
  listDeviceVideo,
  listOriginVideo,
  type VideoCopyList,
} from "./keeper/videoCopies";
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

export function useOriginVideoCopies(enabled: boolean) {
  const [held, setHeld] = useState(false);
  const read = useCallback(
    async (signal: AbortSignal): Promise<VideoCopyList> => {
      const root = await openOpfsRoot();
      if (!root) return { copies: [], sent: new Set(), complete: false };
      const list = await listOriginVideo({
        root,
        locks: navigator.locks ?? null,
        signal,
      });
      if (!signal.aborted && list.copies.length > 0) setHeld(true);
      return list;
    },
    [],
  );
  return { load: enabled && hasBrowserOpfsDirectory() ? read : null, held };
}
