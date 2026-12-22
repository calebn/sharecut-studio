import { describe, expect, it } from "vitest";
import { fixture } from "../../test/inbox/fixtures";
import {
  CLOSE_CAUSES,
  type CloseCause,
  type LocalCopy,
  type NextAttempt,
  REASON_CLASS,
  RECEIPT_CAUSES,
  RECEIPT_PHASES,
  type ReceiptCause,
  REFUSAL_REASONS,
  type RefusalReason,
  REVOCATION_KINDS,
  type RevocationKind,
  type WireState,
} from "./policy";
import {
  disclosureText,
  type GuestReceipt,
  guestReceipt,
  receiptFor,
  refusalReceipt,
} from "./receipt";
import { fromHex, LABELS } from "./wire";
import * as wire from "./wire";

type Expect = [string, string, number, boolean, boolean, string];
type StateJson =
  | { kind: "uploading"; parts: number[]; manifestStaged: boolean }
  | { kind: "staged" | "picked_up" | "needs_review" }
  | { kind: "saved"; savedMac: string }
  | { kind: "closed"; cause: CloseCause; detail: string | null };

type Receipts = {
  disclosure: { host_name: string; staging_days: number; text: string };
  context: {
    link_secret_hex: string;
    envelope_id_hex: string;
    file_sha256_hex: string;
    wav_byte_length: number;
  };
  states: Record<string, StateJson>;
  receipts: [ReceiptCause, LocalCopy, string, ...Expect][];
  guest: [string, LocalCopy, string, ...Expect][];
  refusal: [string, string | null, LocalCopy, string, ...Expect][];
};

type Constants = {
  sizes: Record<string, number>;
  labels: Record<string, string>;
  refusal_reasons: string[];
  revocation_kinds: string[];
  close_causes: string[];
  receipt_causes: string[];
  receipt_phases: string[];
};

const data = fixture<Receipts>("receipts.json");

function attempt(name: string): NextAttempt {
  if (name === "grant") return { kind: "grant" };
  if (name === "unreachable") return { kind: "unreachable" };
  const [kind, value] = name.split(":");
  return kind === "revoked"
    ? {
        kind: "refused",
        reason: "revoked",
        revocation: value as RevocationKind,
      }
    : { kind: "refused", reason: value as RefusalReason, revocation: null };
}

function state(name: string): WireState {
  const found = data.states[name];
  if (!found) throw new Error(`unknown state ${name}`);
  return found.kind === "saved"
    ? { kind: "saved", savedMac: fromHex(found.savedMac) }
    : found;
}

const context = {
  linkSecret: fromHex(data.context.link_secret_hex),
  envelopeId: fromHex(data.context.envelope_id_hex),
  fileSha256: fromHex(data.context.file_sha256_hex),
  wavByteLength: data.context.wav_byte_length,
};

function row(value: GuestReceipt): Expect {
  return [
    value.phase,
    value.text,
    value.bytesStaged,
    value.offersLocalSave,
    value.offersRetry,
    value.hint,
  ];
}

describe("guest receipts match the engine", () => {
  it("every cause, local copy and next attempt", () => {
    expect(data.receipts.length).toBeGreaterThan(1000);
    for (const [cause, local, next, ...expected] of data.receipts) {
      expect(
        row(receiptFor(cause, local, attempt(next))),
        `${cause} ${local} ${next}`,
      ).toEqual(expected);
    }
  });

  it("the envelope state scenarios", () => {
    for (const [name, local, next, ...expected] of data.guest) {
      const shown = guestReceipt(state(name), {
        ...context,
        localCopy: local,
        nextAttempt: attempt(next),
      });
      expect(row(shown), `${name} ${local} ${next}`).toEqual(expected);
    }
  });

  it("the refusal and unreachable scenarios", () => {
    for (const [answer, name, local, next, ...expected] of data.refusal) {
      const value = attempt(answer);
      if (value.kind === "grant") throw new Error("a grant is not an answer");
      const shown = refusalReceipt(value, name ? state(name) : null, {
        ...context,
        localCopy: local,
        nextAttempt: attempt(next),
      });
      expect(row(shown), `${answer} ${name} ${local} ${next}`).toEqual(
        expected,
      );
    }
  });

  it("the disclosure", () => {
    const { host_name, staging_days, text } = data.disclosure;
    expect(disclosureText(host_name, staging_days)).toBe(text);
    expect(disclosureText(host_name)).toBe(text);
  });
});

describe("shared constants", () => {
  const constants = fixture<Constants>("constants.json");

  it("lists the same names as the engine", () => {
    expect([...REFUSAL_REASONS]).toEqual(constants.refusal_reasons);
    expect([...REVOCATION_KINDS]).toEqual(constants.revocation_kinds);
    expect([...CLOSE_CAUSES]).toEqual(constants.close_causes);
    expect([...RECEIPT_CAUSES]).toEqual(constants.receipt_causes);
    expect([...RECEIPT_PHASES]).toEqual(constants.receipt_phases);
    expect(Object.keys(REASON_CLASS).sort()).toEqual(
      [...constants.refusal_reasons].sort(),
    );
  });

  it("has the same sizes and labels", () => {
    for (const [name, value] of Object.entries(constants.sizes)) {
      expect((wire as Record<string, unknown>)[name], name).toBe(value);
    }
    expect(LABELS).toEqual(constants.labels);
  });
});
