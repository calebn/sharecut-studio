/** Fresh `expected_file` attachment and reload-preserving-queue retry on `409 client_outdated`. */

import type { DocumentCommandReply } from "../api";
import { recoverDocument } from "../document/applyDocumentUpdate";
import {
  type DocumentFileSignature,
  type DocumentScope,
  documentAuthority,
  isCurrentDocumentScope,
} from "../document/authorityState";
import { type ApiError, isClientOutdated } from "../utils/apiError";

/**
 * Snapshot the tab's currently known file stamp for `projectPath`, or `undefined`
 * when no stamp is known or a different project is open. Never persisted in
 * IndexedDB: always read fresh right before POSTing so pipelined and replayed
 * commands carry the latest authority.
 */
export function expectedFileForProject(
  projectPath: string,
): DocumentFileSignature | undefined {
  if (documentAuthority.path !== projectPath || documentAuthority.file === null)
    return undefined;
  return {
    mtime_ns: documentAuthority.file.mtime_ns,
    size: documentAuthority.file.size,
  };
}

export type OutdatedPostResult =
  | { kind: "reply"; reply: DocumentCommandReply }
  | { kind: "transport-error"; error: unknown }
  | { kind: "outdated-queued"; failure: ApiError };

export interface OutdatedPostRequest {
  projectPath: string;
  scope: DocumentScope;
  bodyBase: Record<string, unknown>;
  structuralMode: "propose" | "apply" | undefined;
  role: "viewer" | "guest";
  post: (body: Record<string, unknown>) => Promise<DocumentCommandReply>;
  onDispatched?: () => void;
}

function buildWireBody(req: OutdatedPostRequest): Record<string, unknown> {
  const expectedFile = expectedFileForProject(req.projectPath);
  return {
    ...req.bodyBase,
    ...(req.structuralMode ? { structural_mode: req.structuralMode } : {}),
    ...(expectedFile ? { expected_file: expectedFile } : {}),
    role: req.role,
  };
}

/**
 * POST a document command with the freshest `expected_file` stamp. On `409
 * client_outdated`, reload authoritative state via `recoverDocument` (keeping
 * queued rows and `pendingDrafts` intact) and retry ONCE with the refreshed
 * stamp. A second `409 client_outdated` (or failed reload) stops looping and
 * signals the caller to keep the command queued and its draft alive.
 */
export async function postWithExpectedFile(
  req: OutdatedPostRequest,
): Promise<OutdatedPostResult> {
  let reply: DocumentCommandReply;
  try {
    const postPromise = req.post(buildWireBody(req));
    try {
      req.onDispatched?.();
    } catch {
      /* display refresh must not fail a sent command */
    }
    reply = await postPromise;
  } catch (error) {
    return { kind: "transport-error", error };
  }
  if (reply.ok || !isClientOutdated(reply.failure)) {
    return { kind: "reply", reply };
  }
  let canRetry = false;
  if (isCurrentDocumentScope(req.scope) && req.scope.path === req.projectPath) {
    try {
      const reloaded = await recoverDocument(0, req.scope);
      canRetry = reloaded !== null && isCurrentDocumentScope(req.scope);
    } catch {
      canRetry = false;
    }
  }
  if (!canRetry) {
    return { kind: "outdated-queued", failure: reply.failure };
  }
  try {
    reply = await req.post(buildWireBody(req));
  } catch (error) {
    return { kind: "transport-error", error };
  }
  if (!reply.ok && isClientOutdated(reply.failure)) {
    return { kind: "outdated-queued", failure: reply.failure };
  }
  return { kind: "reply", reply };
}
