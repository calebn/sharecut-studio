/** Which local files still need an attempt under the link in force. */

import type { Attempt, LinkRecord } from "./attemptStore";
import {
  type PrepareDeps,
  prepareAttempt,
  segmentKeyFor,
  UnusableSourceError,
} from "./prepare";
import { listSources, readWav, type Source } from "./source";
import { toHex } from "./wire";

/** A file the host could only reject, listed so the guest can still save it. */
export type Unusable = {
  segmentKey: string;
  takeIndex: number;
  segmentIndex: number;
  kind: Source["kind"];
  wavByteLength: number;
};

/** A new link can carry a file whose old attempt ended for the link's sake. */
export function renewable(attempt: Attempt): boolean {
  const { ended } = attempt;
  if (ended && ended !== "source_changed") {
    return (
      ended.reason === "key_mismatch" ||
      ended.reason === "part_conflict" ||
      (ended.reason === "revoked" &&
        (ended.revocation === "link" || ended.revocation === "key_retired"))
    );
  }
  const state = attempt.last?.state;
  if (state?.kind !== "closed") return false;
  return (
    state.cause === "expired" ||
    state.cause === "abandoned" ||
    state.cause === "part_conflict" ||
    state.cause === "key_retired" ||
    state.detail === "link_revoked"
  );
}

export function createScanner(deps: PrepareDeps) {
  const hashes = new Map<string, string>();

  /** Room tone has no stored hash, so it is read once per file version. */
  const sha = async (source: Source): Promise<string | null> => {
    if (source.fileSha256) return source.fileSha256;
    const blob = await readWav(deps.sink, source.wavPath);
    if (!blob) return null;
    const modified = (blob as File).lastModified;
    const version = modified
      ? `${source.wavPath}:${blob.size}:${modified}`
      : null;
    const known = version ? hashes.get(version) : undefined;
    if (known) return known;
    const found = toHex((await deps.digest(blob)).fileSha256);
    if (version) hashes.set(version, found);
    return found;
  };

  /** Prepares what is missing and returns the files that cannot be sent. */
  return async (
    link: LinkRecord,
    withdrawnTakes: ReadonlySet<number>,
  ): Promise<Unusable[]> => {
    const unusable: Unusable[] = [];
    const sources = await listSources(
      deps.sink,
      link.sessionId,
      link.participantId,
    );
    for (const source of sources) {
      if (withdrawnTakes.has(source.takeIndex)) continue;
      const fileSha256 = await sha(source);
      if (fileSha256 === null) continue;
      const key = segmentKeyFor(link, source, fileSha256);
      const current = await deps.store.current(key);
      let replaces: string | null = null;
      if (current) {
        if (current.pruned) continue;
        const attempt = await deps.store.get(current.headerHash);
        const replace =
          attempt === "lost" ||
          (attempt.frozen.capabilityId !== link.capabilityId &&
            renewable(attempt));
        if (!replace) continue;
        replaces = current.headerHash;
      }
      try {
        await prepareAttempt(deps, link, source, replaces);
      } catch (error) {
        if (!(error instanceof UnusableSourceError)) throw error;
        const blob = await readWav(deps.sink, source.wavPath);
        unusable.push({
          segmentKey: key,
          takeIndex: source.takeIndex,
          segmentIndex: source.segmentIndex,
          kind: source.kind,
          wavByteLength: blob?.size ?? 0,
        });
      }
    }
    return unusable;
  };
}
