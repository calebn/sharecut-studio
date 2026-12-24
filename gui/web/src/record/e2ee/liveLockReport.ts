import { useEffect, useEffectEvent } from "react";
import { HELLO_KEEPALIVE_MS, type SendE2ee } from "../monitor/liveKeys";
import type { LiveE2eeLock } from "./liveSetup";

/**
 * Tells the host, through the record socket's `E2ee` relay, that this page
 * can't hear the encrypted room and why (#6557), at once and then as often as
 * a hello, while it stays so: a host that reloads, or a message dropped on a
 * full queue, hears it again within seconds. The host names them in its
 * Alert slot; nothing here holds anything back.
 */
export function useLiveLockReport(
  lock: LiveE2eeLock | null,
  active: boolean,
  send: SendE2ee,
): void {
  const reason = active ? lock : null;
  const tell = useEffectEvent((why: LiveE2eeLock) => {
    send({ kind: "cant", reason: why });
  });
  useEffect(() => {
    if (!reason) return;
    tell(reason);
    const timer = setInterval(() => tell(reason), HELLO_KEEPALIVE_MS);
    return () => clearInterval(timer);
  }, [reason]);
}
