import { useEffect } from "react";
import {
  type AcquiredWakeLockHandle,
  acquireScreenWakeLock,
} from "./videoPreflight";

/**
 * Keeps the screen on while `active`: a phone that locks itself stops the
 * recording. A hidden page loses the lock, so it is asked for again.
 */
export function useScreenWakeLock(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    let lock: Promise<AcquiredWakeLockHandle> | null = null;
    const release = () => void lock?.then((held) => held.release());
    const acquire = () => {
      if (document.visibilityState !== "visible") return;
      release();
      lock = acquireScreenWakeLock();
    };
    acquire();
    document.addEventListener("visibilitychange", acquire);
    return () => {
      document.removeEventListener("visibilitychange", acquire);
      release();
    };
  }, [active]);
}
