/** The recovery page wired to a real client, a fake broker and a fake clock. */

import type { InboxDeps } from "../../record/inbox/inbox";
import type { RecordRecoveryBootstrap } from "../../record/recordBootstrap";
import type { RecordUploadTransport } from "../../record/upload/transport";
import type { OpenInbox } from "../../record/useGuestInbox";
import { PARTICIPANT, SESSION } from "./keeperRig";
import type { Rig } from "./rig";

export const recoveryBootstrap: RecordRecoveryBootstrap = {
  mode: "record_recovery",
  kind: "record",
  token: "recover-tok",
  role: "recovery",
  session_id: SESSION,
  participant_id: PARTICIPANT,
  participant_name: "Ava",
  capabilities: ["recover"],
  episode: { name: "Shot of Truth" },
  build: { capture: false, monitor: false, upload: true },
  takes: [{ take_index: 0, recording_ms: 65_000, stopped_wall_ms: 1000 }],
  uploads: { session_id: SESSION, segments: [] },
  expires_at: "2026-12-11T00:00:00Z",
};

export const hostAway: RecordUploadTransport = {
  status: () => Promise.reject(new TypeError("offline")),
  put: () => Promise.reject(new TypeError("offline")),
};

/** What `openBrowserInbox` does, on the rig's ports instead of a browser's. */
export function openOnRig(
  r: Rig,
  overrides: Partial<InboxDeps> = {},
): OpenInbox {
  return async (args) => {
    const inbox = r.client({
      sink: await args.sink(),
      hostReachable: args.hostReachable,
      filesChanged: args.filesChanged,
      ...overrides,
    });
    await inbox.openLink(args.fragment);
    await inbox.start();
    return inbox;
  };
}

/** Rebuilds the byte arrays of a clone with this realm's constructor. */
function ours(value: unknown): unknown {
  if (Object.prototype.toString.call(value) === "[object Uint8Array]") {
    return new Uint8Array(value as Uint8Array);
  }
  if (typeof value !== "object" || value === null) return value;
  if (value instanceof Blob) return value;
  const held = value as Record<string, unknown>;
  for (const key of Object.keys(held)) held[key] = ours(held[key]);
  return held;
}

/**
 * Under jsdom the database fake clones with Node's `structuredClone`, so bytes
 * read back are not this page's `Uint8Array` and the client refuses them. A
 * browser has one realm. Call the result to restore.
 */
export function cloneIntoThisRealm(): () => void {
  const real = globalThis.structuredClone;
  globalThis.structuredClone = ((value, options) =>
    ours(real(value, options))) as typeof structuredClone;
  return () => {
    globalThis.structuredClone = real;
  };
}
