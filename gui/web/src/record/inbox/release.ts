/** The only place a local WAV is given up, and only on the host's proof. */

import {
  type KeeperReclaimResult,
  type KeeperReclaimTracker,
  reclaimKeeperWav,
} from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type { Attempt, LinkRecord } from "./attemptStore";
import { savedProven } from "./receipt";
import { toHex } from "./wire";

export type ReleaseResult = KeeperReclaimResult | "not_proven" | "kept";

export async function releaseSaved(
  sink: ByteSink,
  attempt: Attempt,
  link: Pick<LinkRecord, "linkSecret">,
  tracker: KeeperReclaimTracker,
  capturing: () => boolean,
): Promise<ReleaseResult> {
  const { kind, wavPath, envelopeId, fileSha256, wavByteLength } =
    attempt.frozen;
  if (kind !== "keeper") return "kept";
  const state = attempt.last?.state;
  const proof = { linkSecret: link.linkSecret, envelopeId, fileSha256 };
  if (state?.kind !== "saved" || !savedProven(state.savedMac, proof)) {
    return "not_proven";
  }
  if (capturing()) return "held";
  return reclaimKeeperWav(sink, wavPath, tracker, {
    file_sha256: toHex(fileSha256),
    byte_length: wavByteLength,
  });
}
