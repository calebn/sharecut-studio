/**
 * Turns one local file into a frozen attempt. Nothing reaches the broker unless
 * the freeze commits.
 */

import { pcmWavHeader } from "../../audio/wavHeader";
import { serializeClipRegions } from "../keeper/clipRegions";
import type { ByteSink } from "../keeper/store";
import type { AttemptStore, Freeze } from "./attemptStore";
import type { DigestWav } from "./digestClient";
import {
  envelopeIdFor,
  headerHash,
  originMac,
  savedCommitFor,
  takeRefFor,
} from "./keys";
import type { LinkRecord } from "./records";
import { makeHeader } from "./seal";
import { readWav, type Source } from "./source";
import {
  checkClipping,
  encodeHeader,
  encodeManifest,
  encodeManifestBody,
  fromHex,
  INPUT_DEVICE_RE,
  type InboxManifest,
  MAX_JOIN_OFFSET_MS,
  MAX_WAV_BYTES,
  ROOM_TONE_MAX_PCM_BYTES,
  ROOM_TONE_TAKE_INDEX,
  toHex,
  WAV_HEADER_LEN,
} from "./wire";

/** A file the host could only reject, so nothing is sent for it. */
export class UnusableSourceError extends Error {
  constructor() {
    super("this recording cannot be sent as it is");
    this.name = "UnusableSourceError";
  }
}

export type PrepareDeps = {
  sink: ByteSink;
  digest: DigestWav;
  store: AttemptStore;
  random: (size: number) => Uint8Array;
  inputDevice: string;
  now: () => number;
};

export function segmentKeyFor(
  link: Pick<LinkRecord, "sessionId" | "participantId">,
  source: Pick<Source, "takeIndex" | "segmentIndex">,
  fileSha256: string,
): string {
  return [
    link.sessionId,
    link.participantId,
    source.takeIndex,
    source.segmentIndex,
    fileSha256,
  ].join("/");
}

/** Metadata never blocks audio: whatever the manifest cannot carry is left out. */
function metadata(source: Source, inputDevice: string) {
  const keeper = source.kind === "keeper";
  const join =
    keeper && source.joinOffsetMs !== null
      ? Math.round(source.joinOffsetMs)
      : null;
  let clipping: string | null = null;
  if (keeper && source.clippingRegions?.length) {
    const text = serializeClipRegions(source.clippingRegions);
    try {
      checkClipping(text);
      clipping = text;
    } catch {
      clipping = null;
    }
  }
  return {
    joinOffsetMs: join !== null && join <= MAX_JOIN_OFFSET_MS ? join : null,
    clipping,
    clippingTruncated: clipping !== null && source.clippingTruncated === true,
    inputDevice: INPUT_DEVICE_RE.test(inputDevice) ? inputDevice : null,
  };
}

/** `"absent"` when there is no local file to send. */
export async function prepareAttempt(
  deps: PrepareDeps,
  link: LinkRecord,
  source: Source,
  replaces: string | null,
): Promise<Freeze | "absent"> {
  const blob = await readWav(deps.sink, source.wavPath);
  if (!blob) return "absent";
  const limit =
    source.kind === "room_tone"
      ? WAV_HEADER_LEN + ROOM_TONE_MAX_PCM_BYTES
      : MAX_WAV_BYTES;
  if (
    blob.size <= WAV_HEADER_LEN ||
    blob.size > limit ||
    (source.byteLength !== undefined && source.byteLength !== blob.size)
  ) {
    throw new UnusableSourceError();
  }
  const digest = await deps.digest(blob);
  const canonical = pcmWavHeader(blob.size - WAV_HEADER_LEN);
  const fileSha256 = toHex(digest.fileSha256);
  if (
    digest.byteLength !== blob.size ||
    canonical.some((byte, i) => digest.header[i] !== byte) ||
    (source.fileSha256 !== undefined && source.fileSha256 !== fileSha256)
  ) {
    throw new UnusableSourceError();
  }
  const takeIndex =
    source.kind === "room_tone" ? ROOM_TONE_TAKE_INDEX : source.takeIndex;
  const segmentIndex = source.kind === "room_tone" ? 0 : source.segmentIndex;
  const takeRef = takeRefFor(link.linkSecret, link.sessionId, takeIndex);
  const envelopeId = envelopeIdFor(
    link.linkSecret,
    takeRef,
    segmentIndex,
    digest.fileSha256,
  );
  const ck = deps.random(32);
  const header = await makeHeader({
    ck,
    envelopeId,
    capabilityId: fromHex(link.capabilityId),
    takeRef,
    segmentIndex,
    wavByteLength: blob.size,
    savedCommit: savedCommitFor(link.linkSecret, envelopeId, digest.fileSha256),
    inboxPk: link.inboxPk,
    recoveryPk: link.recoveryPk,
  });
  const headerBytes = encodeHeader(header);
  const unsigned: InboxManifest = {
    kind: source.kind,
    takeIndex,
    fileSha256: digest.fileSha256,
    ...metadata(source, deps.inputDevice),
    sessionId: link.sessionId,
    participantId: link.participantId,
    partSha256: digest.partSha256,
    originMac: new Uint8Array(32),
  };
  const manifest = encodeManifest({
    ...unsigned,
    originMac: originMac(
      link.linkSecret,
      headerHash(headerBytes),
      encodeManifestBody(unsigned),
    ),
  });
  return deps.store.freeze(
    {
      frozen: {
        v: 1,
        capabilityId: link.capabilityId,
        linkKey: link.key,
        segmentKey: segmentKeyFor(
          link,
          { takeIndex, segmentIndex },
          fileSha256,
        ),
        takeIndex,
        segmentIndex,
        kind: source.kind,
        takeRef,
        envelopeId,
        wavPath: source.wavPath,
        fileSha256: digest.fileSha256,
        wavByteLength: blob.size,
        header: headerBytes,
      },
      sealing: { ck, manifest, partSha256: digest.partSha256 },
    },
    replaces,
    deps.now(),
  );
}
