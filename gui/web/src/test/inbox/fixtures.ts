import { readFileSync } from "node:fs";
import { shake256 } from "@noble/hashes/sha3.js";
import { fromHex } from "../../record/inbox/wire";

export function fixtureText(name: string): string {
  return readFileSync(
    `${process.cwd()}/../../tests/fixtures/guest_inbox/${name}`,
    "utf8",
  );
}

export function fixture<T>(name: string): T {
  return JSON.parse(fixtureText(name)) as T;
}

export type SuiteVector = {
  suite_id: number;
  header_hex: string;
  wrap_info_hex: string;
  envelope_id_hex: string;
  origin_mac_hex: string;
  saved_mac_hex: string;
  file_sha256_hex: string;
  part_ciphertext_sha256_hex: string[];
  part_ciphertext_lengths: number[];
  manifest_ciphertext_hex: string;
  inputs: {
    recovery_seed_hex: string;
    link_secret_hex: string;
    inbox_sk_hex: string;
    inbox_pk_hex: string;
    recovery_sk_hex: string;
    recovery_pk_hex: string;
    ck_hex: string;
    capability_id_hex: string;
    take_ref_hex: string;
    cap_token_hex: string;
    segment_index: number;
    wav_byte_length: number;
    pcm: { xof: string; seed: string; length: number };
    manifest: {
      kind: "keeper" | "room_tone";
      take_index: number;
      join_offset_ms: number | null;
      session_id: string;
      participant_id: string;
      input_device: string | null;
      clipping: string | null;
      clipping_truncated: boolean;
      part_sha256_hex: string[];
    };
  };
};

export function vector(): SuiteVector {
  return fixture<SuiteVector>("suite1_vector.json");
}

export function vectorPcm(v: SuiteVector): Uint8Array {
  const { seed, length } = v.inputs.pcm;
  return shake256(new TextEncoder().encode(seed), { dkLen: length });
}

export function bytes(hex: string): Uint8Array {
  return fromHex(hex);
}
