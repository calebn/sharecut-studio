import { sha256 } from "@noble/hashes/sha2.js";
import { shake256 } from "@noble/hashes/sha3.js";
import { ml_kem768_x25519 } from "@noble/post-quantum/hybrid.js";
import { describe, expect, it } from "vitest";
import { bytes, fixture } from "../../test/inbox/fixtures";
import {
  openManifest,
  openPart,
  unwrapContentKey,
} from "../../test/inbox/hostOpen";
import { wrapContentKey } from "./hpke";
import {
  checkedPublicKeys,
  envelopeIdFor,
  headerHash,
  keyId,
  originMac,
  savedCommitFor,
  wrapInfo,
} from "./keys";
import { makeHeader, sealManifest, sealPart } from "./seal";
import {
  concatBytes,
  encodeFragment,
  encodeHeader,
  encodeHeaderCore,
  encodeManifest,
  encodeManifestBody,
  HEADER_LEN_2,
  InboxFormatError,
  type InboxHeader,
  type InboxManifest,
  isPinned,
  PCM_PART_BYTES,
  type PinnedLinkFragment,
  parseFragment,
  parseHeader,
  SUITE_2,
  toHex,
  WRAP_LEN_2,
  XWING_PK_LEN,
} from "./wire";

type Suite2Vector = {
  suite_id: number;
  kem_id: number;
  fragment: string;
  public_keys_hex: string;
  header_hex: string;
  wrap_info_hex: string;
  envelope_id_hex: string;
  origin_mac_hex: string;
  file_sha256_hex: string;
  part_ciphertext_sha256_hex: string[];
  manifest_ciphertext_hex: string;
  inputs: {
    inbox_sk_hex: string;
    recovery_sk_hex: string;
    link_secret_hex: string;
    ck_hex: string;
    capability_id_hex: string;
    take_ref_hex: string;
    segment_index: number;
    wav_byte_length: number;
    pcm: { seed: string; length: number };
    part_sha256_hex: string[];
  };
};

type Recipient = "inbox" | "recovery";
const v = fixture<Suite2Vector>("suite2_vector.json");
const inboxSk = bytes(v.inputs.inbox_sk_hex);
const recoverySk = bytes(v.inputs.recovery_sk_hex);
const inboxPk = ml_kem768_x25519.getPublicKey(inboxSk);
const recoveryPk = ml_kem768_x25519.getPublicKey(recoverySk);
const linkSecret = bytes(v.inputs.link_secret_hex);
const header = parseHeader(bytes(v.header_hex));

function codeOf(run: () => unknown): string {
  try {
    run();
  } catch (error) {
    if (error instanceof InboxFormatError) return error.code;
    throw error;
  }
  return "accepted";
}

function pinned(): PinnedLinkFragment {
  const fragment = parseFragment(v.fragment);
  if (!isPinned(fragment)) throw new Error("not a version 2 fragment");
  return fragment;
}

const PCM = Uint8Array.from({ length: 1000 }, (_, i) => (i * 11) % 253);

async function freshEnvelope(ekm?: Uint8Array) {
  const ck = sha256(new TextEncoder().encode("ts-sealed-2/ck"));
  const wav = new Uint8Array(44 + PCM.length);
  wav.set(PCM, 44);
  const fileSha = sha256(wav);
  const takeRef = bytes(v.inputs.take_ref_hex);
  const envelopeId = envelopeIdFor(linkSecret, takeRef, 0, fileSha);
  const fields = {
    envelopeId,
    capabilityId: bytes(v.inputs.capability_id_hex),
    takeRef,
    segmentIndex: 0,
    wavByteLength: wav.length,
    savedCommit: savedCommitFor(linkSecret, envelopeId, fileSha),
  };
  let made: InboxHeader;
  if (ekm) {
    const draft: InboxHeader = {
      suiteId: SUITE_2,
      ...fields,
      inboxKeyId: keyId(inboxPk),
      recoveryKeyId: keyId(recoveryPk),
      wrapInbox: new Uint8Array(WRAP_LEN_2),
      wrapRecovery: new Uint8Array(WRAP_LEN_2),
    };
    const info = wrapInfo(encodeHeaderCore(draft));
    made = {
      ...draft,
      wrapInbox: await wrapContentKey(inboxPk, info, ck, ekm),
      wrapRecovery: await wrapContentKey(recoveryPk, info, ck, ekm),
    };
  } else {
    made = await makeHeader({ ck, inboxPk, recoveryPk, ...fields });
  }
  const unsigned: InboxManifest = {
    kind: "keeper",
    takeIndex: 3,
    fileSha256: fileSha,
    joinOffsetMs: null,
    sessionId: "sess-golden.1",
    participantId: "p_1a2b3c4d",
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
      headerHash(encodeHeader(made)),
      encodeManifestBody(unsigned),
    ),
  };
  const part = await sealPart(ck, made, 0, PCM, manifest.partSha256);
  const sealedManifest = await sealManifest(ck, made, encodeManifest(manifest));
  return { ck, header: made, manifest, part, sealedManifest, fileSha };
}

describe("suite 2 vector from Python", () => {
  it("is an X-Wing HPKE suite 2 header", () => {
    expect(v.suite_id).toBe(SUITE_2);
    expect(v.kem_id).toBe(0x647a);
    expect(header.suiteId).toBe(SUITE_2);
    expect(bytes(v.header_hex)).toHaveLength(HEADER_LEN_2);
    expect(toHex(encodeHeader(header))).toBe(v.header_hex);
    expect(toHex(wrapInfo(encodeHeaderCore(header)))).toBe(v.wrap_info_hex);
    expect(header.inboxKeyId).toEqual(keyId(inboxPk));
    expect(header.recoveryKeyId).toEqual(keyId(recoveryPk));
  });

  it.each(["inbox", "recovery"] as const)(
    "opens with the %s key and seals the same bytes",
    async (recipient) => {
      const ck = await unwrapContentKey(
        recipient === "inbox" ? inboxSk : recoverySk,
        header,
        recipient,
      );
      expect(toHex(ck)).toBe(v.inputs.ck_hex);
      const manifest = await openManifest(
        ck,
        header,
        bytes(v.manifest_ciphertext_hex),
      );
      expect(toHex(manifest.originMac)).toBe(v.origin_mac_hex);
      const { seed, length } = v.inputs.pcm;
      const pcm = shake256(new TextEncoder().encode(seed), { dkLen: length });
      const digests: string[] = [];
      for (let seq = 0; seq * PCM_PART_BYTES < pcm.length; seq += 1) {
        const plain = pcm.subarray(
          seq * PCM_PART_BYTES,
          (seq + 1) * PCM_PART_BYTES,
        );
        const sealed = await sealPart(
          ck,
          header,
          seq,
          plain,
          manifest.partSha256,
        );
        digests.push(toHex(sha256(sealed)));
      }
      expect(digests).toEqual(v.part_ciphertext_sha256_hex);
    },
  );

  it("pins both keys, and the broker's copy checks out", () => {
    const fragment = pinned();
    expect(fragment.linkSecret).toEqual(linkSecret);
    expect(encodeFragment(fragment)).toBe(v.fragment);
    const keys = checkedPublicKeys(fragment, bytes(v.public_keys_hex));
    expect(keys.inboxPk).toEqual(inboxPk);
    expect(keys.recoveryPk).toEqual(recoveryPk);
  });

  it("refuses keys that do not match the pins", () => {
    const fragment = pinned();
    const raw = bytes(v.public_keys_hex);
    const flipped = raw.slice();
    flipped[100] = (flipped[100] ?? 0) ^ 1;
    const swapped = concatBytes(
      raw.subarray(XWING_PK_LEN),
      raw.subarray(0, XWING_PK_LEN),
    );
    const other = concatBytes(
      ml_kem768_x25519.getPublicKey(new Uint8Array(32).fill(9)),
      recoveryPk,
    );
    for (const bad of [flipped, swapped, other]) {
      expect(codeOf(() => checkedPublicKeys(fragment, bad))).toBe(
        "inbox_key_pin_mismatch",
      );
    }
    for (const bad of [raw.subarray(1), concatBytes(raw, new Uint8Array(1))]) {
      expect(codeOf(() => checkedPublicKeys(fragment, bad))).toBe(
        "inbox_bad_keys",
      );
    }
  });

  it("parses fragment versions strictly", () => {
    const text = v.fragment;
    expect(text).toHaveLength(151);
    for (const bad of [`Aw${text.slice(2)}`, `AA${text.slice(2)}`]) {
      expect(codeOf(() => parseFragment(bad))).toBe("inbox_bad_fragment");
    }
    for (const bad of [text.slice(0, -4), `${text}AAAA`, `${text}=`]) {
      expect(codeOf(() => parseFragment(bad))).toBe("inbox_bad_fragment");
    }
  });

  it("parses a suite 2 header strictly", () => {
    const good = bytes(v.header_hex);
    const patched = (at: number, value: number) => {
      const out = good.slice();
      out[at] = value;
      return out;
    };
    expect(codeOf(() => parseHeader(good.subarray(1)))).toBe(
      "inbox_bad_header",
    );
    expect(
      codeOf(() => parseHeader(concatBytes(good, new Uint8Array(1)))),
    ).toBe("inbox_bad_header");
    expect(codeOf(() => parseHeader(patched(5, 1)))).toBe("inbox_bad_header");
    expect(codeOf(() => parseHeader(patched(5, 3)))).toBe(
      "inbox_unknown_suite",
    );
    expect(codeOf(() => parseHeader(patched(7, 1)))).toBe("inbox_bad_header");
    expect(codeOf(() => parseHeader(good.subarray(0, 276)))).toBe(
      "inbox_bad_header",
    );
  });
});

describe("suite 2 sealing in the browser", () => {
  it("makes a suite 2 header from X-Wing keys that both keys open", async () => {
    const made = await freshEnvelope();
    expect(made.header.suiteId).toBe(SUITE_2);
    expect(made.header.wrapInbox).toHaveLength(WRAP_LEN_2);
    expect(parseHeader(encodeHeader(made.header))).toEqual(made.header);
    for (const [secret, recipient] of [
      [inboxSk, "inbox"],
      [recoverySk, "recovery"],
    ] as const) {
      const ck = await unwrapContentKey(secret, made.header, recipient);
      expect(ck).toEqual(made.ck);
      const manifest = await openManifest(ck, made.header, made.sealedManifest);
      expect(await openPart(ck, made.header, manifest, 0, made.part)).toEqual(
        PCM,
      );
    }
  });

  it("never mixes suites in one header", async () => {
    const x25519 = new Uint8Array(32).fill(4);
    const fields = {
      envelopeId: new Uint8Array(16),
      capabilityId: new Uint8Array(16),
      takeRef: new Uint8Array(16),
      segmentIndex: 0,
      wavByteLength: 1044,
      savedCommit: new Uint8Array(32),
      ck: new Uint8Array(32),
    };
    await expect(
      makeHeader({ ...fields, inboxPk, recoveryPk: x25519 }),
    ).rejects.toMatchObject({ code: "inbox_unknown_suite" });
    await expect(
      makeHeader({ ...fields, inboxPk: x25519, recoveryPk }),
    ).rejects.toMatchObject({ code: "inbox_unknown_suite" });
    await expect(
      makeHeader({ ...fields, inboxPk: new Uint8Array(33), recoveryPk }),
    ).rejects.toMatchObject({ code: "inbox_bad_field" });
  });

  it("fails to open once any bound header byte changes", async () => {
    const made = await freshEnvelope();
    const raw = encodeHeader(made.header);
    const offsets = [
      8, 24, 40, 56, 67, 68, 76, 84, 116, 1235, 1236, 1283, 1284, 2451,
    ];
    for (const at of offsets) {
      const changed = raw.slice();
      changed[at] = (changed[at] ?? 0) ^ 1;
      const tampered = parseHeader(changed);
      const inboxWrapIntact = at >= 1284;
      const recoveryWrapIntact = at >= 116 && at < 1284;
      const opened = async (secret: Uint8Array, recipient: Recipient) =>
        unwrapContentKey(secret, tampered, recipient).catch(() => null);
      expect(await opened(inboxSk, "inbox")).toEqual(
        inboxWrapIntact ? made.ck : null,
      );
      expect(await opened(recoverySk, "recovery")).toEqual(
        recoveryWrapIntact ? made.ck : null,
      );
      await expect(
        openPart(made.ck, tampered, made.manifest, 0, made.part),
      ).rejects.toThrow();
    }
  });

  it("writes the envelope Python opens", async () => {
    const ekm = sha256(new TextEncoder().encode("ts-sealed-2/ekm"));
    const made = await freshEnvelope(concatBytes(ekm, ekm));
    await expect(
      `${JSON.stringify(
        {
          header_hex: toHex(encodeHeader(made.header)),
          part_hex: [toHex(made.part)],
          manifest_ciphertext_hex: toHex(made.sealedManifest),
          pcm_sha256_hex: toHex(sha256(PCM)),
          file_sha256_hex: toHex(made.fileSha),
          ck_hex: toHex(made.ck),
        },
        null,
        2,
      )}\n`,
    ).toMatchFileSnapshot(
      "../../../../../tests/fixtures/guest_inbox/ts_sealed_suite2.json",
    );
  });
});
