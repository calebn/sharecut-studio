import { type HostRoomKeys, hostRoomKeys } from "./hostRoomKeys";
import { toB64u } from "./roomKeyWrap";

/** Server challenge asking this active hosting browser for one room's ephemeral invite keys. */
export type InviteKeysRequestMsg = {
  plane: "record";
  type: "InviteKeysRequest";
  request_id: string;
  session_id: string;
};

export type InviteKeysSender = (frame: Record<string, unknown>) => unknown;

/** Type guard for an incoming ``InviteKeysRequest`` frame on the host record plane. */
export function isInviteKeysRequest(msg: unknown): msg is InviteKeysRequestMsg {
  if (typeof msg !== "object" || msg === null) return false;
  const candidate = msg as Record<string, unknown>;
  return (
    candidate.plane === "record" &&
    candidate.type === "InviteKeysRequest" &&
    typeof candidate.request_id === "string" &&
    candidate.request_id.length > 0 &&
    typeof candidate.session_id === "string" &&
    candidate.session_id.length > 0
  );
}

/**
 * Answer one host-only ``InviteKeysRequest`` with the public host key fingerprint
 * and 32-byte link secret for the room's URL fragment. The host's non-extractable
 * signing key never leaves IndexedDB or WebCrypto.
 */
export async function answerInviteKeysRequest(
  msg: InviteKeysRequestMsg,
  send: InviteKeysSender,
  loadKeys: (sessionId: string) => Promise<HostRoomKeys> = hostRoomKeys,
): Promise<boolean> {
  try {
    const keys = await loadKeys(msg.session_id);
    const linkSecretB64u = toB64u(keys.linkSecret);
    keys.linkSecret.fill(0);
    send({
      type: "InviteKeysResponse",
      request_id: msg.request_id,
      session_id: msg.session_id,
      host_fingerprint: keys.fingerprint,
      link_secret: linkSecretB64u,
    });
    return true;
  } catch {
    return false;
  }
}
