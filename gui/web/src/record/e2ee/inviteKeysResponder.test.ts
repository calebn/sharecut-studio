import { describe, expect, it, vi } from "vitest";
import type { HostRoomKeys } from "./hostRoomKeys";
import {
  answerInviteKeysRequest,
  isInviteKeysRequest,
} from "./inviteKeysResponder";
import { fromB64u, LINK_SECRET_BYTES, toB64u } from "./roomKeyWrap";
import { readRoomLinkKeys, withRoomLinkKeys } from "./roomLink";

const FAKE_FINGERPRINT = "A".repeat(43);

function makeFakeKeys(): HostRoomKeys {
  const secret = new Uint8Array(LINK_SECRET_BYTES);
  for (let i = 0; i < secret.length; i += 1) {
    secret[i] = (i * 7 + 13) & 0xff;
  }
  return {
    identity: {
      signingKey: { extractable: false } as unknown as CryptoKey,
      publicKey: "fake-public-key",
    },
    fingerprint: FAKE_FINGERPRINT,
    linkSecret: secret,
    persisted: true,
  };
}

describe("inviteKeysResponder", () => {
  it("recognizes valid InviteKeysRequest frames and rejects malformed ones", () => {
    expect(
      isInviteKeysRequest({
        plane: "record",
        type: "InviteKeysRequest",
        request_id: "req-1",
        session_id: "rec_123",
      }),
    ).toBe(true);
    expect(
      isInviteKeysRequest({
        plane: "session",
        type: "InviteKeysRequest",
        request_id: "req-1",
        session_id: "rec_123",
      }),
    ).toBe(false);
    expect(
      isInviteKeysRequest({
        plane: "record",
        type: "InviteKeysRequest",
        request_id: "",
        session_id: "rec_123",
      }),
    ).toBe(false);
    expect(isInviteKeysRequest(null)).toBe(false);
  });

  it("answers with host fingerprint and 32-byte base64url link secret without exposing signingKey", async () => {
    const fakeKeys = makeFakeKeys();
    const expectedSecretB64u = toB64u(fakeKeys.linkSecret);
    const send = vi.fn();
    const loadKeys = vi.fn().mockResolvedValue(fakeKeys);

    const ok = await answerInviteKeysRequest(
      {
        plane: "record",
        type: "InviteKeysRequest",
        request_id: "req-42",
        session_id: "rec_abc",
      },
      send,
      loadKeys,
    );

    expect(ok).toBe(true);
    expect(loadKeys).toHaveBeenCalledWith("rec_abc");
    expect(send).toHaveBeenCalledTimes(1);
    const frame = send.mock.calls[0]?.[0] as Record<string, unknown>;
    expect(frame).toEqual({
      type: "InviteKeysResponse",
      request_id: "req-42",
      session_id: "rec_abc",
      host_fingerprint: FAKE_FINGERPRINT,
      link_secret: expectedSecretB64u,
    });
    expect("signingKey" in frame).toBe(false);
    expect("identity" in frame).toBe(false);

    // The temporary copy of linkSecret is wiped right after encoding.
    expect(fakeKeys.linkSecret.every((byte) => byte === 0)).toBe(true);

    // Round-trips cleanly through roomLink.ts fragment parser.
    const url = withRoomLinkKeys("https://studio.example/rec/tok", {
      hostFingerprint: String(frame.host_fingerprint),
      linkSecret: fromB64u(String(frame.link_secret)),
    });
    const parsed = readRoomLinkKeys(new URL(url).hash);
    expect(parsed?.hostFingerprint).toBe(FAKE_FINGERPRINT);
    expect(parsed ? toB64u(parsed.linkSecret) : "").toBe(expectedSecretB64u);
  });

  it("returns false without throwing when hostRoomKeys fails", async () => {
    const send = vi.fn();
    const loadKeys = vi
      .fn()
      .mockRejectedValue(new Error("WebCrypto unavailable"));

    const ok = await answerInviteKeysRequest(
      {
        plane: "record",
        type: "InviteKeysRequest",
        request_id: "req-99",
        session_id: "rec_fail",
      },
      send,
      loadKeys,
    );

    expect(ok).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });
});
