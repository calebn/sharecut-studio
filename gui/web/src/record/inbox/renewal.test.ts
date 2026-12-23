import { describe, expect, it } from "vitest";
import { recordOf, refusal } from "../../test/inbox/reach";
import type { Refused, WireState } from "./policy";
import { mayReplace } from "./renewal";

const UPLOADING: WireState = {
  kind: "uploading",
  parts: [],
  manifestStaged: false,
};
const replaced = (next: Refused, linkInForce: string) =>
  mayReplace(recordOf(UPLOADING, 1, next), linkInForce, false);

describe("a reserved upload whose next call would be refused", () => {
  it.each([
    refusal("expired"),
    refusal("key_mismatch"),
    refusal("revoked", "link"),
    refusal("revoked", "key_retired"),
  ])("goes to a newer link: $reason $revocation", (next) => {
    const attempt = recordOf(UPLOADING, 1, next);
    expect(replaced(next, "newer")).toBe(true);
    expect(replaced(next, attempt.frozen.linkKey)).toBe(false);
  });

  it.each([
    refusal("revoked", "removed"),
    refusal("revoked", "consent"),
    refusal("revoked", "tombstone"),
    refusal("revoked", "guest_withdrew"),
    refusal("no_entitlement"),
    refusal("over_quota"),
    refusal("entitlement_unavailable"),
  ])("stays with the old link: $reason $revocation", (next) => {
    expect(replaced(next, "newer")).toBe(false);
  });
});
