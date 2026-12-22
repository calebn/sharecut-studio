/** Reads what is stored and what is on disk, as `plan` and `view` take it. */

import { guestOf, withdrawalKey } from "./attemptStore";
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
    if (!blob) return { ...unknown, gone: true };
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
  const intact = new Set(attempts.map((attempt) => attempt.headerHash));
  /* Takes whose attempt is recorded as current but cannot be read. */
  const lost = new Set(
    [...current]
      .filter(
        ([segmentKey, hash]) =>
          guestOf(segmentKey) === guest && !intact.has(hash),
      )
      .map(([segmentKey]) =>
        withdrawalKey(guest, Number(segmentKey.split("/")[2])),
      ),
  );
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
    lost,
    withdrawals,
    requests,
    restarts: new Set(requests.restarts),
  };
}

/** The size alone cannot tell a re-recording from the file that was frozen. */
function sameContent(
  probe: FileProbe,
  attempt: Attempt,
  file: FileFact | undefined,
): FileProbe {
  if (!file || (probe !== "present" && probe !== "unknown")) return probe;
  if (file.segmentKey === null) return "unknown";
  return file.segmentKey === attempt.frozen.segmentKey ? probe : "replaced";
}

export async function probeAttempts(
  deps: InboxDeps,
  attempts: readonly Attempt[],
  files: readonly FileFact[],
): Promise<Map<string, FileProbe>> {
  const probes = new Map<string, FileProbe>();
  const listed = new Map(files.map((file) => [file.source.wavPath, file]));
  for (const attempt of attempts) {
    const { wavPath, wavByteLength } = attempt.frozen;
    probes.set(
      attempt.headerHash,
      sameContent(
        await probeFile(deps.sink, wavPath, wavByteLength),
        attempt,
        listed.get(wavPath),
      ),
    );
  }
  return probes;
}
