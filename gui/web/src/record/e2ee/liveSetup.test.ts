import { renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const keys = vi.hoisted(() => ({
  fingerprint: "F".repeat(43),
  linkSecret: new Uint8Array(32).fill(7),
  identity: null,
  persisted: true,
}));

vi.mock("./hostRoomKeys", () => ({
  hostRoomKeys: vi.fn(async (sessionId: string) => {
    if (sessionId === "s_broken") throw new Error("no keys");
    return keys;
  }),
}));

import {
  LIVE_E2EE_ON,
  liveE2eeKey,
  personLiveE2ee,
  useHostLiveE2ee,
} from "./liveSetup";

const linkKeys = {
  hostFingerprint: "H".repeat(43),
  linkSecret: new Uint8Array(32).fill(3),
};

describe("what the live room needs for encryption (#6557)", () => {
  it("is off until people without keys are told", () => {
    expect(LIVE_E2EE_ON).toBe(false);
    expect(personLiveE2ee("s_1", "sfu", null)).toEqual({
      setup: null,
      blocked: false,
    });
  });

  it("gives a person the keys from their link, through the media server only", () => {
    const state = personLiveE2ee("s_1", "sfu", linkKeys, true);
    expect(state.blocked).toBe(false);
    expect(state.setup).toEqual({
      role: "person",
      roomId: "s_1",
      hostFingerprint: linkKeys.hostFingerprint,
      linkSecret: linkKeys.linkSecret,
    });
    expect(personLiveE2ee("s_1", "mesh", linkKeys, true)).toEqual({
      setup: null,
      blocked: false,
    });
  });

  it("holds a person's live media back when their link has no keys", () => {
    expect(personLiveE2ee("s_1", "sfu", null, true)).toEqual({
      setup: null,
      blocked: true,
    });
    expect(personLiveE2ee(null, "sfu", linkKeys, true).blocked).toBe(true);
  });

  it("gives the host the room's kept keys, holding live media back until then", async () => {
    const { result } = renderHook(() => useHostLiveE2ee("s_1", "sfu", true));
    expect(result.current).toEqual({ setup: null, blocked: true });
    await waitFor(() => expect(result.current.blocked).toBe(false));
    expect(result.current.setup).toEqual({ role: "host", roomId: "s_1", keys });
  });

  it("keeps the host's live media held back when the keys can't be had", async () => {
    const { result } = renderHook(() =>
      useHostLiveE2ee("s_broken", "sfu", true),
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(result.current).toEqual({ setup: null, blocked: true });
  });

  it("asks nothing of the host browser to browser, or while off", () => {
    expect(
      renderHook(() => useHostLiveE2ee("s_1", "mesh", true)).result.current,
    ).toEqual({
      setup: null,
      blocked: false,
    });
    expect(
      renderHook(() => useHostLiveE2ee("s_1", "sfu", false)).result.current
        .blocked,
    ).toBe(false);
  });

  it("names each setup so a new one starts the room again", () => {
    expect(liveE2eeKey(null)).toBe("");
    const person = personLiveE2ee("s_1", "sfu", linkKeys, true).setup;
    expect(liveE2eeKey(person)).toBe(`person:s_1:${linkKeys.hostFingerprint}`);
  });
});
