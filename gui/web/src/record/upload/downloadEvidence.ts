import { PCM_WAV_HEADER_BYTES } from "../../audio/wavHeader";
import { confirmationCopy } from "../audioConfirmation";
import { readExclusion } from "../keeper/exclusion";
import { keeperFileFingerprint } from "../keeper/fingerprint";
import { pending } from "../keeper/reconcile";
import {
  type ByteSink,
  copyBuffer,
  keeperMetaMatchesPath,
  keeperMetaPath,
  keeperSegmentPaths,
  parseKeeperMeta,
} from "../keeper/store";

export const waitingCopy = confirmationCopy({
  available: false,
  waiting: true,
});
export function downloadNotice(
  available: boolean,
  waiting: boolean,
  unavailable: boolean,
) {
  if (!waiting && !unavailable) return;
  throw new Error(
    [
      available ? "Only available audio was downloaded." : "",
      confirmationCopy({ available, waiting, unavailable }),
    ]
      .filter(Boolean)
      .join(" "),
  );
}

type Download =
  | { kind: "absent" | "excluded" }
  | { kind: "waiting" | "unavailable"; size: number }
  | { kind: "available"; blob: Blob; complete: boolean };

// Never trust a file list from a previous scan. Reconciliation replaces the
// WAV before publishing its metadata. Bracket the File snapshot with the
// metadata reads so an old longer file cannot inherit a new confirmation.
export async function downloadEvidence(
  sink: ByteSink,
  path: string,
  exporting = false,
): Promise<Download> {
  try {
    return await snapshot(sink, path, exporting);
  } catch {
    // One unreadable file must not block confirmed copies in the same folder.
    return { kind: "unavailable", size: 0 };
  }
}
async function snapshot(
  sink: ByteSink,
  path: string,
  exporting: boolean,
): Promise<Download> {
  const sidecar = keeperMetaPath(path);
  const before = await sink.read(sidecar);
  if (readExclusion(before, path)) return { kind: "excluded" };
  const blob = sink.readBlob
    ? await sink.readBlob(path)
    : await sink
        .read(path)
        .then(
          (bytes) =>
            bytes && new Blob([copyBuffer(bytes)], { type: "audio/wav" }),
        );
  if (!blob) return { kind: "absent" };
  const meta = parseKeeperMeta(before);
  const provisional = await sink.isProvisional?.(path);
  const after = await sink.read(sidecar);
  if (
    !before ||
    !after ||
    !meta ||
    !keeperMetaMatchesPath(meta, path) ||
    before.length !== after.length ||
    !before.every((byte, i) => after[i] === byte) ||
    (provisional &&
      (!meta.fileSha256 ||
        meta.byteLength !== blob.size ||
        PCM_WAV_HEADER_BYTES + 2 * meta.samplesWritten !== blob.size ||
        (exporting &&
          (await keeperFileFingerprint(sink, path, blob))?.fileSha256 !==
            meta.fileSha256))) ||
    (meta.byteLength !== undefined && meta.byteLength !== blob.size) ||
    blob.size < PCM_WAV_HEADER_BYTES + 2
  )
    return {
      kind:
        blob.size >= PCM_WAV_HEADER_BYTES + 2 &&
        (pending(before, path) || pending(after, path))
          ? "waiting"
          : "unavailable",
      size: blob.size,
    };
  return { kind: "available", blob, complete: meta.complete };
}

export async function keeperDownloadAvailability(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
) {
  let waiting = false;
  let available = false;
  let unavailable = false;
  for await (const { wavPath } of keeperSegmentPaths(
    sink,
    sessionId,
    participantId,
    lastTakeIndex,
  )) {
    const entry = await downloadEvidence(sink, wavPath);
    waiting ||= entry.kind === "waiting" && entry.size > PCM_WAV_HEADER_BYTES;
    available ||= entry.kind === "available";
    unavailable ||= entry.kind === "unavailable";
    if (waiting && available && unavailable) break;
  }
  return { waiting, available, unavailable };
}
