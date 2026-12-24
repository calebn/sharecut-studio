import { useEffect, useEffectEvent } from "react";
import type { CantHearReason } from "../monitor/e2eeBus";
import { HELLO_KEEPALIVE_MS, type SendE2ee } from "../monitor/liveKeys";
import type { LiveE2eeLock } from "./liveSetup";

/**
 * Why this page can't hear the encrypted room, for the host: what it knew
 * before joining (`lock`), else `encrypt-failed` once its monitor's browser
 * refused to encrypt a track (`refused`), else nothing.
 */
export function cantHearReport(
  lock: LiveE2eeLock | null,
  refused: boolean,
): CantHearReason | null {
  return lock ?? (refused ? "encrypt-failed" : null);
}

/**
 * Tells the host, through the record socket's `E2ee` relay, that this page
 * can't hear the encrypted room and why (#6557), at once and then as often as
 * a hello, while it stays so: a host that reloads, or a message dropped on a
 * full queue, hears it again within seconds. The host names them in its
 * Alert slot; nothing here holds anything back, and nothing here loosens the
 * encryption: a refused track stays unsent and unplayed.
 */
export function useLiveLockReport(
  reason: CantHearReason | null,
  active: boolean,
  send: SendE2ee,
): void {
  const why = active ? reason : null;
  const tell = useEffectEvent((told: CantHearReason) => {
    send({ kind: "cant", reason: told });
  });
  useEffect(() => {
    if (!why) return;
    tell(why);
    const timer = setInterval(() => tell(why), HELLO_KEEPALIVE_MS);
    return () => clearInterval(timer);
  }, [why]);
}
