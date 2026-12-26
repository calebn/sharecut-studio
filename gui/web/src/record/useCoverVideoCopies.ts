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
  { phase, onDevice, unplacedCount }: VideoSendSummary,
  /** Parts the host holds that their files on the device don't record. */
  held: ReadonlySet<string> | null,
): ((signal: AbortSignal) => Promise<VideoCopyList>) | null {
  const sessionId = identity?.sessionId ?? null;
  const participantId = identity?.participantId ?? null;
  const mayBeOnDevice = onDevice || unplacedCount > 0 || phase === "checking";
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
      const list = await listDeviceVideo({
        root,
        sessionId,
        participantId,
        locks: navigator.locks ?? null,
        signal,
      });
      return held
        ? {
            ...list,
            copies: list.copies.filter((copy) => !held.has(copy.key)),
            sent: new Set([...list.sent, ...held]),
          }
        : list;
    };
  }, [sessionId, participantId, mayBeOnDevice, held]);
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
