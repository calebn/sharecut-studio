import { sha256 } from "@noble/hashes/sha2.js";
import { ml_kem768_x25519 } from "@noble/post-quantum/hybrid.js";
import { describe, expect, it } from "vitest";
import { bytes, fixture } from "../../test/inbox/fixtures";
import { concatBytes, toHex, XWING_ENC_LEN, XWING_PK_LEN } from "./wire";
import { XWing, XWingKey } from "./xwing";

type XWingRow = {
  seed_hex: string;
  pk_hex: string;
  ct_hex: string;
  ss_hex: string;
};

const label = (text: string) => sha256(new TextEncoder().encode(text));

/** Fixed seeds and encapsulation randomness, so the rows are reproducible. */
function browserRows(): (XWingRow & { eseed_hex: string })[] {
  return [0, 1, 2, 3].map((i) => {
    const seed = label(`sharecut-xwing-ts/seed/${i}`);
    const eseed = concatBytes(
      label(`sharecut-xwing-ts/eseed-mlkem/${i}`),
      label(`sharecut-xwing-ts/eseed-x25519/${i}`),
    );
    const pk = ml_kem768_x25519.getPublicKey(seed);
    const { cipherText, sharedSecret } = ml_kem768_x25519.encapsulate(
      pk,
      eseed,
    );
    return {
      seed_hex: toHex(seed),
      eseed_hex: toHex(eseed),
      pk_hex: toHex(pk),
      ct_hex: toHex(cipherText),
      ss_hex: toHex(sharedSecret),
    };
  });
}

describe("X-Wing", () => {
  it("has the draft's sizes", () => {
    expect(ml_kem768_x25519.lengths.publicKey).toBe(XWING_PK_LEN);
    expect(ml_kem768_x25519.lengths.cipherText).toBe(XWING_ENC_LEN);
    expect(ml_kem768_x25519.lengths.seed).toBe(32);
    expect(new XWing().id).toBe(0x647a);
  });

  it("writes the vectors Python checks", async () => {
    const rows = browserRows();
    for (const row of rows) {
      expect(
        toHex(
          ml_kem768_x25519.decapsulate(bytes(row.ct_hex), bytes(row.seed_hex)),
        ),
      ).toBe(row.ss_hex);
    }
    await expect(`${JSON.stringify(rows, null, 2)}\n`).toMatchFileSnapshot(
      "../../../../../tests/fixtures/guest_inbox/xwing_ts.json",
    );
  });

  it("opens what Python encapsulated", () => {
    const rows = fixture<{ xwing: XWingRow[] }>("suite2_vector.json").xwing;
    expect(rows).toHaveLength(3);
    for (const row of rows) {
      const seed = bytes(row.seed_hex);
      expect(toHex(ml_kem768_x25519.getPublicKey(seed))).toBe(row.pk_hex);
      expect(toHex(ml_kem768_x25519.decapsulate(bytes(row.ct_hex), seed))).toBe(
        row.ss_hex,
      );
    }
  });

  it("is an HPKE KEM that round-trips and checks its key types", async () => {
    const kem = new XWing();
    const pair = kem.pairOf(label("pair"));
    const ekm = new Uint8Array(64).fill(3);
    const sent = await kem.encap({
      recipientPublicKey: pair.publicKey,
      ekm: ekm.buffer,
    });
    expect(sent.enc.byteLength).toBe(XWING_ENC_LEN);
    const again = await kem.encap({
      recipientPublicKey: pair.publicKey,
      ekm: ekm.buffer,
    });
    expect(new Uint8Array(again.enc)).toEqual(new Uint8Array(sent.enc));
    const opened = await kem.decap({ recipientKey: pair, enc: sent.enc });
    expect(new Uint8Array(opened)).toEqual(new Uint8Array(sent.sharedSecret));
    await expect(
      kem.encap({ recipientPublicKey: pair.privateKey }),
    ).rejects.toThrow("not an X-Wing public key");
    await expect(
      kem.decap({ recipientKey: pair.privateKey, enc: new Uint8Array(1119) }),
    ).rejects.toThrow("1120 bytes");
    await expect(
      kem.encap({
        recipientPublicKey: pair.publicKey,
        ekm: new Uint8Array(32).buffer,
      }),
    ).rejects.toThrow("64 bytes");
    expect(() => new XWingKey("public", new Uint8Array(32))).toThrow();
    const restored = await kem.deserializePublicKey(
      await kem.serializePublicKey(pair.publicKey),
    );
    expect(restored).toEqual(pair.publicKey);
  });
});
