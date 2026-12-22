import { sha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import { bytes, vector } from "../../test/inbox/fixtures";
import { wrapContentKey } from "./hpke";
import {
  envelopeIdFor,
  headerHash,
  keyId,
  originMac,
  savedCommitFor,
  wrapInfo,
} from "./keys";
import { sealManifest, sealPart } from "./seal";
import {
  encodeHeader,
  encodeHeaderCore,
  encodeManifest,
  encodeManifestBody,
  type InboxHeader,
  type InboxManifest,
  toHex,
  WRAP_LEN,
} from "./wire";

const PCM = Uint8Array.from({ length: 1000 }, (_, i) => (i * 7) % 251);

describe("browser-sealed envelope", () => {
  it("is what Python opens", async () => {
    const inputs = vector().inputs;
    const linkSecret = bytes(inputs.link_secret_hex);
    const takeRef = bytes(inputs.take_ref_hex);
    const ck = sha256(new TextEncoder().encode("ts-sealed/ck"));
    const wav = new Uint8Array(44 + PCM.length);
    wav.set(PCM, 44);
    const fileSha = sha256(wav);
    const envelopeId = envelopeIdFor(linkSecret, takeRef, 0, fileSha);
    const inboxPk = bytes(inputs.inbox_pk_hex);
    const recoveryPk = bytes(inputs.recovery_pk_hex);
    const draft: InboxHeader = {
      envelopeId,
      capabilityId: bytes(inputs.capability_id_hex),
      takeRef,
      segmentIndex: 0,
      wavByteLength: wav.length,
      inboxKeyId: keyId(inboxPk),
      recoveryKeyId: keyId(recoveryPk),
      savedCommit: savedCommitFor(linkSecret, envelopeId, fileSha),
      wrapInbox: new Uint8Array(WRAP_LEN),
      wrapRecovery: new Uint8Array(WRAP_LEN),
    };
    const info = wrapInfo(encodeHeaderCore(draft));
    const ekm = sha256(new TextEncoder().encode("ts-sealed/ekm"));
    const header: InboxHeader = {
      ...draft,
      wrapInbox: await wrapContentKey(inboxPk, info, ck, ekm),
      wrapRecovery: await wrapContentKey(recoveryPk, info, ck, ekm),
    };
    const unsigned: InboxManifest = {
      kind: "keeper",
      takeIndex: inputs.manifest.take_index,
      fileSha256: fileSha,
      joinOffsetMs: null,
      sessionId: inputs.manifest.session_id,
      participantId: inputs.manifest.participant_id,
      inputDevice: "ts-mic",
      clipping: null,
      clippingTruncated: false,
      partSha256: [sha256(PCM)],
      originMac: new Uint8Array(32),
    };
    const manifest = {
      ...unsigned,
      originMac: originMac(
        linkSecret,
        headerHash(encodeHeader(header)),
        encodeManifestBody(unsigned),
      ),
    };
    const part = await sealPart(ck, header, 0, PCM, manifest.partSha256);
    const sealedManifest = await sealManifest(
      ck,
      header,
      encodeManifest(manifest),
    );
    await expect(
      `${JSON.stringify(
        {
          header_hex: toHex(encodeHeader(header)),
          part_hex: [toHex(part)],
          manifest_ciphertext_hex: toHex(sealedManifest),
          pcm_sha256_hex: toHex(sha256(PCM)),
          file_sha256_hex: toHex(fileSha),
          ck_hex: toHex(ck),
        },
        null,
        2,
      )}\n`,
    ).toMatchFileSnapshot(
      "../../../../../tests/fixtures/guest_inbox/ts_sealed.json",
    );
  });
});
