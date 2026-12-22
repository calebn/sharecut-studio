/** Reads what is stored and what is on disk, as `plan` and `view` take it. */

import { guestOf } from "./attemptStore";
import type { InboxDeps } from "./ports";
import { segmentKeyFor } from "./prepare";
import type { Attempt } from "./records";
import {
  type FileFact,
  type FileProbe,
  listSources,
  probeFile,
  readWav,
  type Source,
} from "./source";
import { linkInForce } from "./view";

export type Stored = Awaited<ReturnType<typeof readStored>>;

async function factOf(
  deps: InboxDeps,
  source: Source,
  hashed: ReadonlyMap<string, string>,
): Promise<FileFact> {
  const unknown = { source, segmentKey: null, size: 0, version: "" };
  if (source.unreadable) return unknown;
  try {
    const blob = await readWav(deps.sink, source.wavPath);
    if (!blob) return unknown;
    const modified =
      (await deps.sink.modifiedAt?.(source.wavPath)) ??
      (blob as File).lastModified ??
      0;
    const version = `${source.wavPath}:${blob.size}:${modified}`;
    const segmentKey = source.fileSha256
      ? segmentKeyFor(deps, source, source.fileSha256)
      : (hashed.get(version) ?? null);
    return { source, segmentKey, size: blob.size, version };
  } catch {
    return { ...unknown, source: { ...source, unreadable: true } };
  }
}

/** Null when the folder cannot be listed just now. */
export async function readFiles(
  deps: InboxDeps,
  hashed: ReadonlyMap<string, string>,
): Promise<FileFact[] | null> {
  try {
    const sources = await listSources(
      deps.sink,
      deps.sessionId,
      deps.participantId,
    );
    const facts: FileFact[] = [];
    for (const source of sources) {
      facts.push(await factOf(deps, source, hashed));
    }
    return facts;
  } catch {
    return null;
  }
}

export async function readStored(deps: InboxDeps) {
  const { store, sessionId, participantId } = deps;
  const guest = `${sessionId}/${participantId}`;
  const links = (await store.links()).filter(
    (link) =>
      link.sessionId === sessionId && link.participantId === participantId,
  );
  const attempts = (await store.all()).filter(
    (attempt) => guestOf(attempt.frozen.segmentKey) === guest,
  );
  const current = await store.currents();
  const withdrawals = new Map(
    (await store.withdrawals())
      .filter((w) => w.key.startsWith(`${guest}/`))
      .map((w) => [w.key, w]),
  );
  const requests = await store.requests(guest);
  return {
    guest,
    links,
    linkInForce: linkInForce(links),
    attempts,
    current,
    withdrawals,
    requests,
    restarts: new Set(requests.restarts),
  };
}

export async function probeAttempts(
  deps: InboxDeps,
  attempts: readonly Attempt[],
): Promise<Map<string, FileProbe>> {
  const probes = new Map<string, FileProbe>();
  for (const { headerHash, frozen } of attempts) {
    probes.set(
      headerHash,
      await probeFile(deps.sink, frozen.wavPath, frozen.wavByteLength),
    );
  }
  return probes;
}
