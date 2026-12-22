import { sha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import { bytes, fixture, vector, vectorPcm } from "../../test/inbox/fixtures";
import {
  openManifest,
  openPart,
  unwrapContentKey,
} from "../../test/inbox/hostOpen";
import { sealBase, wrapContentKey } from "./hpke";
import {
  capTokenFor,
  constantTimeEqual,
  envelopeIdFor,
  headerHash,
  originMac,
  savedCommitFor,
  savedMacFor,
  takeRefFor,
  wrapInfo,
} from "./keys";
import { makeHeader, sealManifest, sealPart } from "./seal";
import {
  encodeHeader,
  encodeHeaderCore,
  encodeManifest,
  encodeManifestBody,
  fromHex,
  type InboxManifest,
  PCM_PART_BYTES,
  parseHeader,
  toHex,
} from "./wire";

const v = vector();
const inputs = v.inputs;
const header = parseHeader(bytes(v.header_hex));
const pcm = vectorPcm(v);
const linkSecret = bytes(inputs.link_secret_hex);
const ck = bytes(inputs.ck_hex);

function vectorParts(): Uint8Array[] {
  const out: Uint8Array[] = [];
  for (let at = 0; at < pcm.length; at += PCM_PART_BYTES) {
    out.push(pcm.subarray(at, at + PCM_PART_BYTES));
  }
  return out;
}

function vectorManifest(): InboxManifest {
  const m = inputs.manifest;
  const unsigned: InboxManifest = {
    kind: m.kind,
    takeIndex: m.take_index,
    fileSha256: bytes(v.file_sha256_hex),
    joinOffsetMs: m.join_offset_ms,
    sessionId: m.session_id,
    participantId: m.participant_id,
    inputDevice: m.input_device,
    clipping: m.clipping,
    clippingTruncated: m.clipping_truncated,
    partSha256: m.part_sha256_hex.map(bytes),
    originMac: new Uint8Array(32),
  };
  const mac = originMac(
    linkSecret,
    headerHash(encodeHeader(header)),
    encodeManifestBody(unsigned),
  );
  return { ...unsigned, originMac: mac };
}

describe("suite 1 golden vector", () => {
  it("derives every id and proof", () => {
    const take = takeRefFor(
      linkSecret,
      inputs.manifest.session_id,
      inputs.manifest.take_index,
    );
    expect(toHex(take)).toBe(inputs.take_ref_hex);
    const fileSha = bytes(v.file_sha256_hex);
    const envelope = envelopeIdFor(
      linkSecret,
      take,
      inputs.segment_index,
      fileSha,
    );
    expect(toHex(envelope)).toBe(v.envelope_id_hex);
    expect(toHex(savedMacFor(linkSecret, envelope, fileSha))).toBe(
      v.saved_mac_hex,
    );
    expect(toHex(savedCommitFor(linkSecret, envelope, fileSha))).toBe(
      toHex(header.savedCommit),
    );
    expect(toHex(capTokenFor(linkSecret))).toBe(inputs.cap_token_hex);
    expect(toHex(wrapInfo(encodeHeaderCore(header)))).toBe(v.wrap_info_hex);
    expect(toHex(vectorManifest().originMac)).toBe(v.origin_mac_hex);
    expect(toHex(sha256(pcm))).not.toBe(v.file_sha256_hex);
  });

  it("seals parts and the manifest byte for byte", async () => {
    const manifest = vectorManifest();
    const parts = vectorParts();
    const sealed = [];
    for (const [seq, part] of parts.entries()) {
      sealed.push(await sealPart(ck, header, seq, part, manifest.partSha256));
    }
    expect(sealed.map((part) => toHex(sha256(part)))).toEqual(
      v.part_ciphertext_sha256_hex,
    );
    expect(sealed.map((part) => part.length)).toEqual(
      v.part_ciphertext_lengths,
    );
    const m = await sealManifest(ck, header, encodeManifest(manifest));
    expect(toHex(m)).toBe(v.manifest_ciphertext_hex);
    expect(await openManifest(ck, header, m)).toEqual(manifest);
    const last = sealed.length - 1;
    const part = sealed[last];
    if (!part) throw new Error("no parts");
    expect(await openPart(ck, header, manifest, last, part)).toEqual(
      parts[last],
    );
  });

  it("opens the committed wraps with both keys", async () => {
    for (const recipient of ["inbox", "recovery"] as const) {
      const sk = bytes(inputs[`${recipient}_sk_hex`]);
      expect(toHex(await unwrapContentKey(sk, header, recipient))).toBe(
        inputs.ck_hex,
      );
    }
  });
});

describe("suite 1 sealing", () => {
  it("makes wraps that both keys open and no two alike", async () => {
    const args = {
      ck,
      envelopeId: header.envelopeId,
      capabilityId: header.capabilityId,
      takeRef: header.takeRef,
      segmentIndex: header.segmentIndex,
      wavByteLength: header.wavByteLength,
      savedCommit: header.savedCommit,
      inboxPk: bytes(inputs.inbox_pk_hex),
      recoveryPk: bytes(inputs.recovery_pk_hex),
    };
    const one = await makeHeader(args);
    const two = await makeHeader(args);
    expect(toHex(encodeHeaderCore(one))).toBe(toHex(encodeHeaderCore(header)));
    expect(toHex(one.wrapInbox)).not.toBe(toHex(two.wrapInbox));
    for (const recipient of ["inbox", "recovery"] as const) {
      const sk = bytes(inputs[`${recipient}_sk_hex`]);
      expect(toHex(await unwrapContentKey(sk, one, recipient))).toBe(
        inputs.ck_hex,
      );
    }
    await expect(
      unwrapContentKey(bytes(inputs.recovery_sk_hex), one, "inbox"),
    ).rejects.toThrow();
  });

  it("refuses a low-order recipient key", async () => {
    await expect(
      wrapContentKey(new Uint8Array(32), new Uint8Array(1), ck),
    ).rejects.toThrow();
  });

  it("matches the CFRG vector for this suite", async () => {
    const c = fixture<{
      info: string;
      ikmE: string;
      pkRm: string;
      enc: string;
      encryption: { aad: string; ct: string; pt: string };
    }>("cfrg_hpke_x25519_aes256gcm.json");
    const out = await sealBase(
      fromHex(c.pkRm),
      fromHex(c.info),
      fromHex(c.encryption.pt),
      fromHex(c.encryption.aad),
      fromHex(c.ikmE),
    );
    expect(toHex(out.enc)).toBe(c.enc);
    expect(toHex(out.ct)).toBe(c.encryption.ct);
  });

  it("refuses to seal plaintext that changed since it was hashed", async () => {
    const manifest = vectorManifest();
    const part = vectorParts()[2];
    if (!part) throw new Error("no part");
    const changed = part.slice();
    changed[0] = (changed[0] ?? 0) ^ 1;
    await expect(
      sealPart(ck, header, 2, changed, manifest.partSha256),
    ).rejects.toMatchObject({ code: "source_changed" });
    await expect(
      sealPart(ck, header, 2, part.subarray(1), manifest.partSha256),
    ).rejects.toMatchObject({ code: "source_changed" });
  });

  it("compares proofs without stopping early", () => {
    expect(constantTimeEqual(new Uint8Array([1]), new Uint8Array([1]))).toBe(
      true,
    );
    expect(constantTimeEqual(new Uint8Array([1]), new Uint8Array([2]))).toBe(
      false,
    );
    expect(constantTimeEqual(new Uint8Array([1]), new Uint8Array(2))).toBe(
      false,
    );
  });
});
